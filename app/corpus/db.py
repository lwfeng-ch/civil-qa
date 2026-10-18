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

from .parser import Article

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id             TEXT PRIMARY KEY,
    law            TEXT NOT NULL,
    law_abbr       TEXT NOT NULL,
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
                a.id, a.law, a.law_abbr, a.article_no, a.article_no_cn,
                a.part, a.subpart, a.chapter, a.section, a.text, len(a.text),
                a.effective_date, a.status, a.source_file,
            )
            for a in articles
        ]
        conn.executemany(
            """INSERT INTO articles
               (id, law, law_abbr, article_no, article_no_cn, part, subpart, chapter,
                section, text, char_len, effective_date, status, source_file)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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
            "SELECT id, char_len FROM articles ORDER BY char_len DESC LIMIT 3"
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
