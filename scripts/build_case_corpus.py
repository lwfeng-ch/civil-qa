"""权威案例库构建脚本：把公开权威案例语料规范化为可检索的案例库。

    python scripts/build_case_corpus.py            # 构建 + 打印覆盖统计
    python scripts/build_case_corpus.py --check     # 只做完整性校验，不重建
    python scripts/build_case_corpus.py --report    # 额外输出逐编覆盖明细

数据源（data/raw/case_corpus/，CC0，来自最高人民法院官方发布渠道）：
  - guiding-cases/  指导性案例，最高法审判委员会讨论通过，带 relatedLaws 字段
  - gazette-cases/  《最高人民法院公报》案例，带案号、审理法院、原文链接

设计取舍：
1. **不做旧法自动映射。** 指导性案例大量适用《合同法》《物权法》《侵权责任法》，
   这些条文在民法典中序号并不对应。把「合同法第424条」自动映射成某条民法典条文，
   一旦映射错，问答系统会输出看似有据的错误引用——法律场景不可接受。
   因此只做「明示引用」映射，旧法引用单独记录在 case_other_citations，供人工复核。
2. **区分引用强度。** relatedLaws/裁判依据 段落里的引用记为 `holding`（裁判依据）；
   仅在其他段落出现的记为 `mention`（论述提及），后者权重更低。
3. **不伪造裁判日期。** 指导性案例只有发布日期（publishedAt），公报只有刊载年份，
   没有可靠判决日期时不写 decision_date，避免下游把发布日当裁判日。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.corpus.cn_number import cn_to_int  # noqa: E402

RAW_DIR = ROOT / "data" / "raw" / "case_corpus"
OUT_DIR = ROOT / "data" / "cases"
DB_PATH = OUT_DIR / "cases.db"
JSONL_PATH = OUT_DIR / "cases.jsonl"

CIVIL_CODE = "中华人民共和国民法典"
EXPECTED_ARTICLES = 1260

_NUM = r"[0-9]+|[一二三四五六七八九十百千零〇两]+"
# 《中华人民共和国合同法》第四百二十四条
_LAW_CITE_RE = re.compile(rf"《([^》]{{2,40}})》\s*第\s*({_NUM})\s*条")
# 民法典第五百七十七条 / 民法典第 577 条（不带书名号）
_BARE_CITE_RE = re.compile(rf"(?:^|[^》])(民法典)\s*第\s*({_NUM})\s*条")

# 法律简称归一：不同来源写法不一致，不归一会导致同一部法被统计成多个
_LAW_ALIAS = {
    "中华人民共和国民法典": "民法典",
    "民法典": "民法典",
    "中华人民共和国合同法": "合同法",
    "中华人民共和国物权法": "物权法",
    "中华人民共和国侵权责任法": "侵权责任法",
    "中华人民共和国民法通则": "民法通则",
    "中华人民共和国婚姻法": "婚姻法",
    "中华人民共和国继承法": "继承法",
    "中华人民共和国民事诉讼法": "民事诉讼法",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    case_id       TEXT PRIMARY KEY,
    source_type   TEXT NOT NULL,      -- guiding | gazette
    source_name   TEXT NOT NULL,
    title         TEXT NOT NULL,
    case_number   TEXT,
    court         TEXT,
    doc_type      TEXT,
    published_at  TEXT,               -- 发布/刊载时间，不是裁判日期
    keywords      TEXT,               -- JSON array
    gist          TEXT,               -- 裁判要旨/裁判摘要
    body          TEXT,               -- 基本案情 + 裁判理由 + 裁判结果
    source_url    TEXT NOT NULL,      -- 可回溯核验的官方链接
    raw_file      TEXT,
    char_len      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS case_articles (
    case_id     TEXT NOT NULL,
    article_no  INTEGER NOT NULL,     -- 民法典条文序号，1..1260
    relation    TEXT NOT NULL,        -- holding | mention
    evidence    TEXT,                 -- 命中的原文片段，便于人工复核
    PRIMARY KEY (case_id, article_no, relation)
);

-- 非民法典的引用（含已废止旧法），单独存放，不进入民法典检索通道
CREATE TABLE IF NOT EXISTS case_other_citations (
    case_id    TEXT NOT NULL,
    law_abbr   TEXT NOT NULL,
    article_no INTEGER,
    raw        TEXT,
    PRIMARY KEY (case_id, law_abbr, article_no, raw)
);

CREATE TABLE IF NOT EXISTS case_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_ca_article ON case_articles(article_no);
CREATE INDEX IF NOT EXISTS idx_cases_source ON cases(source_type);

CREATE VIRTUAL TABLE IF NOT EXISTS cases_fts USING fts5(
    title, keywords, gist, body,
    content='cases', content_rowid='rowid', tokenize='trigram'
);
"""


def _join(value) -> str:
    """案例正文字段在源数据里是 list[str]，统一拼成文本。"""
    if not value:
        return ""
    if isinstance(value, str):
        return value.strip()
    return "\n".join(str(x).strip() for x in value if str(x).strip())


def _scan(text: str) -> list[tuple[str, int, str]]:
    """从文本中抽取（法律简称, 条文号, 原文片段）。"""
    out: list[tuple[str, int, str]] = []
    for m in _LAW_CITE_RE.finditer(text):
        law_raw, num = m.group(1), m.group(2)
        law = _LAW_ALIAS.get(law_raw.strip())
        if not law:
            continue
        try:
            no = cn_to_int(num) if not num.isdigit() else int(num)
        except ValueError:
            continue
        out.append((law, no, m.group(0)))
    for m in _BARE_CITE_RE.finditer(text):
        num = m.group(2)
        try:
            no = cn_to_int(num) if not num.isdigit() else int(num)
        except ValueError:
            continue
        out.append(("民法典", no, m.group(0)))
    return out


def _load_guiding(path: Path) -> dict:
    d = json.loads(path.read_text(encoding="utf-8"))
    gist = _join(d.get("gist"))
    body = "\n".join(
        filter(None, [_join(d.get("facts")), _join(d.get("reasoning")), _join(d.get("result"))])
    )
    # relatedLaws 是最高法标注的裁判依据，权重最高
    holding_text = _join(d.get("relatedLaws"))
    return {
        "case_id": d.get("id") or f"guiding-{d.get('number')}",
        "source_type": "guiding",
        "source_name": "最高人民法院指导性案例",
        "title": d.get("title") or "",
        "case_number": "",
        "court": "",
        "doc_type": "指导性案例",
        "published_at": d.get("publishedAt") or "",
        "keywords": json.dumps(d.get("keywords") or [], ensure_ascii=False),
        "gist": gist,
        "body": body,
        "source_url": d.get("sourceUrl") or "",
        "raw_file": str(path.relative_to(RAW_DIR)).replace("\\", "/"),
        "_holding": holding_text,
        "_rest": f"{gist}\n{body}",
    }


def _load_gazette(path: Path) -> dict:
    d = json.loads(path.read_text(encoding="utf-8"))
    summary = _join(d.get("summary"))
    body = _join(d.get("body"))
    return {
        "case_id": d.get("id") or path.stem,
        "source_type": "gazette",
        "source_name": "《最高人民法院公报》",
        "title": d.get("title") or "",
        "case_number": d.get("caseNumber") or "",
        "court": d.get("court") or "",
        "doc_type": d.get("docType") or "",
        "published_at": d.get("issueYear") or "",
        "keywords": "[]",
        "gist": summary,
        "body": body,
        "source_url": d.get("sourceUrl") or "",
        "raw_file": str(path.relative_to(RAW_DIR)).replace("\\", "/"),
        "_holding": "",
        "_rest": f"{summary}\n{body}",
    }


def _case_files(sub: str, prefix: str) -> list[Path]:
    """目录里有 manifest.json 等非案例文件，必须按前缀筛掉，否则会出现空壳案例。"""
    return sorted(p for p in (RAW_DIR / sub).glob("*.json") if p.stem.startswith(prefix))


def collect() -> list[dict]:
    cases: list[dict] = []
    for path in _case_files("guiding-cases", "guiding-"):
        cases.append(_load_guiding(path))
    for path in _case_files("gazette-cases", "gazette-"):
        cases.append(_load_gazette(path))
    # 没有标题或没有原文链接的，无法核验，不进库
    return [c for c in cases if c["title"] and c["source_url"]]


def extract_citations(case: dict) -> tuple[list[tuple[int, str, str]], Counter]:
    """返回（民法典条文映射, 其他法律引用计数）。"""
    art: dict[tuple[int, str], str] = {}
    others: Counter = Counter()

    for law, no, raw in _scan(case["_holding"]):
        if law == "民法典":
            if 1 <= no <= EXPECTED_ARTICLES:
                art[(no, "holding")] = raw
        else:
            others[(law, no, raw)] += 1

    for law, no, raw in _scan(case["_rest"]):
        if law == "民法典":
            if 1 <= no <= EXPECTED_ARTICLES and (no, "holding") not in art:
                art.setdefault((no, "mention"), raw)
        else:
            others[(law, no, raw)] += 1

    return [(no, rel, ev) for (no, rel), ev in art.items()], others


def build(reset: bool = True) -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if reset and DB_PATH.exists():
        DB_PATH.unlink()

    cases = collect()
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executescript(SCHEMA)
        stats = Counter()
        art_counter: Counter = Counter()
        other_law_counter: Counter = Counter()
        jsonl_lines = []

        for c in cases:
            arts, others = extract_citations(c)
            body = c["body"]
            conn.execute(
                "INSERT OR REPLACE INTO cases (case_id, source_type, source_name, title, "
                "case_number, court, doc_type, published_at, keywords, gist, body, "
                "source_url, raw_file, char_len) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    c["case_id"], c["source_type"], c["source_name"], c["title"],
                    c["case_number"], c["court"], c["doc_type"], c["published_at"],
                    c["keywords"], c["gist"], body, c["source_url"], c["raw_file"],
                    len(body) + len(c["gist"]),
                ),
            )
            for no, rel, ev in arts:
                conn.execute(
                    "INSERT OR REPLACE INTO case_articles (case_id, article_no, relation, evidence) "
                    "VALUES (?,?,?,?)",
                    (c["case_id"], no, rel, ev),
                )
                art_counter[no] += 1
            for (law, no, raw), n in others.items():
                conn.execute(
                    "INSERT OR REPLACE INTO case_other_citations (case_id, law_abbr, article_no, raw) "
                    "VALUES (?,?,?,?)",
                    (c["case_id"], law, no, raw),
                )
                other_law_counter[law] += n
            if arts:
                stats["有民法典条文映射的案例"] += 1
            stats[c["source_type"]] += 1

            jsonl_lines.append(json.dumps({
                "case_id": c["case_id"], "source_type": c["source_type"],
                "title": c["title"], "case_number": c["case_number"],
                "court": c["court"], "published_at": c["published_at"],
                "gist": c["gist"][:500], "source_url": c["source_url"],
                "articles": [{"article_no": no, "relation": rel} for no, rel, _ in arts],
            }, ensure_ascii=False))

        conn.executemany(
            "INSERT OR REPLACE INTO case_meta (key, value) VALUES (?,?)",
            [
                ("total_cases", str(len(cases))),
                ("covered_articles", str(len(art_counter))),
                ("expected_articles", str(EXPECTED_ARTICLES)),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    JSONL_PATH.write_text("\n".join(jsonl_lines) + "\n", encoding="utf-8")
    return {
        "total_cases": len(cases),
        "stats": dict(stats),
        "covered_articles": len(art_counter),
        "top_articles": art_counter.most_common(15),
        "other_laws": other_law_counter.most_common(10),
    }


def check() -> int:
    """完整性校验：库能开、条数对得上、映射不越界、链接不空。"""
    if not DB_PATH.exists():
        print(f"[FAIL] 案例库不存在：{DB_PATH}")
        return 1
    conn = sqlite3.connect(DB_PATH)
    try:
        total = conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
        arts = conn.execute("SELECT COUNT(DISTINCT article_no) FROM case_articles").fetchone()[0]
        bad = conn.execute(
            "SELECT COUNT(*) FROM case_articles WHERE article_no < 1 OR article_no > ?",
            (EXPECTED_ARTICLES,),
        ).fetchone()[0]
        no_url = conn.execute("SELECT COUNT(*) FROM cases WHERE source_url = ''").fetchone()[0]
        orphan = conn.execute(
            "SELECT COUNT(*) FROM case_articles WHERE case_id NOT IN (SELECT case_id FROM cases)"
        ).fetchone()[0]
        print(f"案例总数        : {total}")
        print(f"已覆盖民法典条文: {arts} / {EXPECTED_ARTICLES} "
              f"（{arts / EXPECTED_ARTICLES:.1%}）")
        print(f"越界条文映射    : {bad}")
        print(f"缺 source_url   : {no_url}")
        print(f"孤儿映射        : {orphan}")
        ok = bad == 0 and orphan == 0 and no_url == 0 and total > 0
        print("结论: " + ("通过" if ok else "存在异常"))
        return 0 if ok else 1
    finally:
        conn.close()


def report() -> None:
    """按民法典各编统计案例覆盖，用于判断哪些编还缺数据。"""
    conn = sqlite3.connect(DB_PATH)
    part_ranges = [
        ("总则", 1, 204), ("物权", 205, 462), ("合同", 463, 988),
        ("人格权", 989, 1039), ("婚姻家庭", 1040, 1118), ("继承", 1119, 1163),
        ("侵权责任", 1164, 1258), ("附则", 1259, 1260),
    ]
    try:
        print(f"{'编':<8}{'条文区间':<16}{'有案例条文':>10}{'条文总数':>10}{'覆盖率':>10}")
        for name, lo, hi in part_ranges:
            n = conn.execute(
                "SELECT COUNT(DISTINCT article_no) FROM case_articles WHERE article_no BETWEEN ? AND ?",
                (lo, hi),
            ).fetchone()[0]
            span = hi - lo + 1
            print(f"{name:<8}{f'{lo}-{hi}':<16}{n:>10}{span:>10}{n / span:>9.1%}")
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="构建民法典权威案例库")
    ap.add_argument("--check", action="store_true", help="只校验，不重建")
    ap.add_argument("--report", action="store_true", help="输出分编覆盖明细")
    args = ap.parse_args()

    if args.check:
        return check()

    summary = build()
    print("=" * 62)
    print("案例库构建完成")
    print("=" * 62)
    print(f"输出       : {DB_PATH.relative_to(ROOT)}")
    print(f"索引清单   : {JSONL_PATH.relative_to(ROOT)}")
    print(f"案例总数   : {summary['total_cases']}")
    for k, v in summary["stats"].items():
        print(f"  {k} : {v}")
    print(f"覆盖条文   : {summary['covered_articles']} / {EXPECTED_ARTICLES} "
          f"（{summary['covered_articles'] / EXPECTED_ARTICLES:.1%}）")
    print(f"热门条文   : {summary['top_articles']}")
    print(f"其他法律引用: {summary['other_laws']}")
    if args.report:
        print()
        report()
    return check()


if __name__ == "__main__":
    raise SystemExit(main())
