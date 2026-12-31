"""SQLite 结构化存储：条文元数据的单一事实源。

为什么用 SQLite 而不是「一个大 JSON」：
  1. 元数据过滤（编/章/时效/条号）本质是结构化查询，SQL 比内存遍历更可验证；
  2. 全文索引、会话、评测结果可以共用一套事务边界；
  3. 零外部服务，答辩现场断网可跑。

规模化路径：10 万条以上把 articles 表迁到 PostgreSQL（pgvector 存向量），
检索服务不改接口，只换 repository 实现。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

from .parser import Article, article_body


def article_record(row: sqlite3.Row) -> dict:
    """旧库的正文和长度都按新解析规则返回，无需改写磁盘数据。"""
    record = dict(row)
    record["text"] = article_body(record["text"])
    if "char_len" in record:
        record["char_len"] = len(record["text"])
    return record


SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id             TEXT PRIMARY KEY,
    law            TEXT NOT NULL,
    law_abbr       TEXT NOT NULL,
    statute        TEXT NOT NULL DEFAULT '',
    article_no     INTEGER NOT NULL,
    article_no_cn  TEXT NOT NULL,
    part           TEXT,
    subpart        TEXT,
    chapter        TEXT,
    section        TEXT,
    text           TEXT NOT NULL,
    char_len       INTEGER NOT NULL,
    effective_date TEXT,
    status         TEXT DEFAULT '现行有效',
    source_file    TEXT
);
CREATE INDEX IF NOT EXISTS idx_articles_no ON articles(article_no);
-- 按法检索（扩语料 2026-11-14）：多法语料里 article_no 会跨法重复，
-- 单靠 idx_articles_no 无法回答「《劳动合同法》第30条」这类查询。
-- 注意法名只是**软维度**：这里提供的是查询能力，检索层不得把它当硬过滤。
CREATE INDEX IF NOT EXISTS idx_articles_law ON articles(law_abbr, article_no);
CREATE INDEX IF NOT EXISTS idx_articles_statute ON articles(statute, article_no);
CREATE INDEX IF NOT EXISTS idx_articles_part ON articles(part, chapter);
CREATE INDEX IF NOT EXISTS idx_articles_status ON articles(status);

CREATE TABLE IF NOT EXISTS build_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
    text,
    content='articles',
    content_rowid='rowid',
    tokenize='trigram'
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    conn.create_function("article_body", 1, article_body, deterministic=True)
    return conn


def build_db(articles: Iterable[Article], path: str | Path, meta: dict | None = None) -> int:
    p = Path(path)
    if p.exists():
        p.unlink()
    conn = connect(p)
    try:
        conn.executescript(SCHEMA)
        rows = [
            (
                a.id, a.law, a.law_abbr, a.statute or a.law_abbr, a.article_no, a.article_no_cn,
                a.part, a.subpart, a.chapter, a.section, a.text, len(a.text),
                a.effective_date, a.status, a.source_file,
            )
            for a in articles
        ]
        conn.executemany(
            """INSERT INTO articles
               (id, law, law_abbr, statute, article_no, article_no_cn, part, subpart, chapter,
                section, text, char_len, effective_date, status, source_file)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        conn.execute("INSERT INTO articles_fts(articles_fts) VALUES('rebuild')")
        for k, v in (meta or {}).items():
            conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES (?,?)", (k, str(v)))
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def load_meta(path: str | Path) -> dict[str, dict]:
    conn = connect(path)
    try:
        rows = conn.execute(
            "SELECT id, part, subpart, chapter, section, article_no, status, char_len FROM articles"
        ).fetchall()
        return {r["id"]: dict(r) for r in rows}
    finally:
        conn.close()


def stats(path: str | Path) -> dict:
    conn = connect(path)
    try:
        total = conn.execute("SELECT COUNT(*) c FROM articles").fetchone()["c"]
        by_part = {
            r["part"]: r["c"]
            for r in conn.execute(
                "SELECT part, COUNT(*) c FROM articles GROUP BY part ORDER BY MIN(article_no)"
            )
        }
        by_status = {
            r["status"]: r["c"]
            for r in conn.execute("SELECT status, COUNT(*) c FROM articles GROUP BY status")
        }
        longest = conn.execute(
            "SELECT id, length(article_body(text)) AS char_len FROM articles ORDER BY char_len DESC LIMIT 3"
        ).fetchall()
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM build_meta")}
        return {
            "total": total,
            "by_part": by_part,
            "by_status": by_status,
            "longest": [dict(r) for r in longest],
            "meta": meta,
        }
    finally:
        conn.close()


def fts_search(path: str | Path, query: str, limit: int = 20) -> list[tuple[str, float]]:
    """trigram 全文检索，作为 BM25 之外的第二路词法召回（可选）。"""
    conn = connect(path)
    try:
        rows = conn.execute(
            """SELECT a.id AS id, bm25(articles_fts) AS score
               FROM articles_fts JOIN articles a ON a.rowid = articles_fts.rowid
               WHERE articles_fts MATCH ?
               ORDER BY score LIMIT ?""",
            (_fts_escape(query), limit),
        ).fetchall()
        return [(r["id"], -float(r["score"])) for r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def _fts_escape(query: str) -> str:
    cleaned = "".join(ch for ch in query if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    return f'"{cleaned}"' if cleaned else '""'


def descendants(path: str | Path, part: str) -> list[str]:
    conn = connect(path)
    try:
        return [
            r["id"]
            for r in conn.execute("SELECT id FROM articles WHERE part = ? ORDER BY article_no", (part,))
        ]
    finally:
        conn.close()


def law_stats(path: str | Path) -> dict[str, dict]:
    """按法统计：条数、首末条号、缺号。多法语料入库后的第一道自检。

    为什么单独给一个函数：`stats()` 的 by_part 是民法典语料的概念，
    多法之后「编」不再唯一标识一部法（单行法多数没有「编」），
    要么按 law_abbr 分组看条数，要么根本看不出哪部法缺条。
    """
    conn = connect(path)
    try:
        rows = conn.execute(
            """SELECT law_abbr, COUNT(*) AS c, MIN(article_no) AS lo, MAX(article_no) AS hi
               FROM articles GROUP BY law_abbr ORDER BY MIN(rowid)"""
        ).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            nos = {
                x["article_no"]
                for x in conn.execute(
                    "SELECT article_no FROM articles WHERE law_abbr = ?", (r["law_abbr"],)
                )
            }
            out[r["law_abbr"]] = {
                "total": r["c"],
                "first_no": r["lo"],
                "last_no": r["hi"],
                "missing": [i for i in range(1, (r["hi"] or 0) + 1) if i not in nos],
            }
        return out
    finally:
        conn.close()


def by_law(path: str | Path, law_abbr: str) -> list[dict]:
    """按法检索：某部法律的条文（按条号排序）。

    法名是**软维度**：给人按法浏览、给评测按法取样用，不参与检索层硬过滤——
    跨法问题一旦把法名当硬过滤，召回归零（与 hybrid 的硬过滤/软先验分级一致）。
    """
    conn = connect(path)
    try:
        rows = conn.execute(
            """SELECT id, law, law_abbr, statute, article_no, article_no_cn, chapter, section, text
               FROM articles WHERE law_abbr = ? OR statute = ? ORDER BY article_no""",
            (law_abbr, law_abbr),
        ).fetchall()
        return [article_record(r) for r in rows]
    finally:
        conn.close()
