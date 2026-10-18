"""法律文本结构化解析：按「编 / 分编 / 章 / 节 / 条」切分，以条为最小单元。"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from .cn_number import int_to_cn

ARTICLE_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)条[\s\u3000]*(.*)$")
HEADING_RE = re.compile(r"^(#{1,6})\s*(.*?)\s*$")
PART_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)编[\s\u3000]*(.*)$")
SUBPART_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)分编[\s\u3000]*(.*)$")
CHAPTER_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)章[\s\u3000]*(.*)$")
SECTION_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)节[\s\u3000]*(.*)$")


@dataclass
class Article:
    law: str
    law_abbr: str
    article_no: int
    article_no_cn: str
    text: str
    part: str = ""
    subpart: str = ""
    chapter: str = ""
    section: str = ""
    effective_date: str = ""
    status: str = "现行有效"
    source_file: str = ""

    @property
    def id(self) -> str:
        return f"《{self.law_abbr}》#第{self.article_no}条"

    @property
    def citation(self) -> str:
        return f"《{self.law}》第{self.article_no_cn}条"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["id"] = self.id
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Article":
        d = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**d)

    def context_label(self) -> str:
        bits = [b for b in (self.part, self.subpart, self.chapter, self.section) if b]
        return " / ".join(bits)


@dataclass
class ParseStats:
    total: int = 0
    unique: int = 0
    first_no: int | None = None
    last_no: int | None = None
    missing: list[int] = field(default_factory=list)
    duplicated: list[int] = field(default_factory=list)
    by_file: dict[str, int] = field(default_factory=dict)

    def ok(self) -> bool:
        return not self.missing and not self.duplicated


def parse_file(path: str | Path, law: str, law_abbr: str, effective_date: str = "") -> list[Article]:
    p = Path(path)
    lines = p.read_text(encoding="utf-8").splitlines()

    part = subpart = chapter = section = ""
    articles: list[Article] = []
    cur_no: int | None = None
    cur_cn = ""
    buf: list[str] = []
    cur_ctx: dict[str, str] = {}
    law_title_seen = False

    def flush() -> None:
        nonlocal cur_no, buf
        if cur_no is None:
            return
        text = "\n".join(x.strip() for x in buf).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        articles.append(
            Article(
                law=law,
                law_abbr=law_abbr,
                article_no=cur_no,
                article_no_cn=cur_cn,
                text=text,
                part=cur_ctx.get("part", ""),
                subpart=cur_ctx.get("subpart", ""),
                chapter=cur_ctx.get("chapter", ""),
                section=cur_ctx.get("section", ""),
                effective_date=effective_date,
                source_file=p.name,
            )
        )
        cur_no = None
        buf = []

    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            if cur_no is not None:
                buf.append("")
            continue
        if line.strip().startswith("<!--"):
            continue

        h = HEADING_RE.match(line)
        if h:
            flush()
            title = h.group(2).strip()
            if not title:
                # 空标题（如孤立的「##」）只用于分节，不改变层级上下文
                continue
            m = SUBPART_RE.match(title)
            if m:
                subpart = title
                chapter = section = ""
            elif PART_RE.match(title):
                part, subpart, chapter, section = title, "", "", ""
            elif CHAPTER_RE.match(title):
                chapter, section = title, ""
            elif SECTION_RE.match(title):
                section = title
            else:
                # 编名（本语料写作「# 总则」「# 合同编」，不带「第X编」前缀）
                if title.startswith("中华人民共和国") and not law_title_seen:
                    law_title_seen = True
                elif title:
                    part, subpart, chapter, section = title, "", "", ""
            continue

        m = ARTICLE_RE.match(line.strip())
        if m:
            flush()
            cur_cn = f"第{m.group(1)}条"
            cur_no = _parse_no(m.group(1))
            cur_ctx = {"part": part, "subpart": subpart, "chapter": chapter, "section": section}
            rest = m.group(2).strip()
            buf = [rest] if rest else []
            continue

        if cur_no is not None:
            buf.append(line)

    flush()
    return articles


def _parse_no(cn: str) -> int:
    from .cn_number import cn_to_int

    return cn_to_int(cn)


def parse_dir(
    raw_dir: str | Path,
    law: str,
    law_abbr: str,
    effective_date: str = "",
    pattern: str = "*.md",
) -> list[Article]:
    files = sorted(Path(raw_dir).glob(pattern))
    if not files:
        raise FileNotFoundError(f"语料目录为空: {raw_dir}")
    out: list[Article] = []
    for f in files:
        out.extend(parse_file(f, law, law_abbr, effective_date))
    out.sort(key=lambda a: a.article_no)
    return out


def validate(articles: Iterable[Article], expected_total: int | None = None) -> ParseStats:
    items = list(articles)
    nos = [a.article_no for a in items]
    stats = ParseStats(total=len(items), unique=len(set(nos)))
    stats.first_no = min(nos) if nos else None
    stats.last_no = max(nos) if nos else None
    seen: set[int] = set()
    for n in nos:
        if n in seen:
            stats.duplicated.append(n)
        seen.add(n)
    if nos:
        upper = expected_total or max(nos)
        stats.missing = [i for i in range(1, upper + 1) if i not in seen]
    by_file: dict[str, int] = {}
    for a in items:
        by_file[a.source_file] = by_file.get(a.source_file, 0) + 1
    stats.by_file = by_file
    return stats


def save_jsonl(articles: Iterable[Article], path: str | Path) -> int:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with p.open("w", encoding="utf-8", newline="\n") as f:
        for a in articles:
            f.write(json.dumps(a.to_dict(), ensure_ascii=False) + "\n")
            n += 1
    return n


def load_jsonl(path: str | Path) -> list[Article]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"索引不存在: {p}，请先执行 `python -m app.cli ingest`")
    out: list[Article] = []
    with p.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(Article.from_dict(json.loads(line)))
    return out
