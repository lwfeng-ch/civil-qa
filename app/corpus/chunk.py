"""款级子块（parent-child）：把「条」细化成可检索的小单元，命中子块后回填父条。

为什么这么切
------------
1. **先看实测，再看设计。** 《民法典》1260 条的真实长度分布是
   p50=64 字、p90=145 字、p99=235 字、max=398 字；含换行的「多段条」443 条，
   但按空行硬切会产出大量 8-20 字碎片（第511条会被切成 13 段、第278条 21 段）。
   碎片单独 embed 会丢上下文，「但是当事人另有约定的除外」单切出来等于废块。
   所以**短条（≤180 字，约 96%）整条一个块，不切**。
2. **只切真正长的条文（>180 字，54 条）**，且是**贪心合并式**切分：
   以空行分段为最小单元，按累计长度吸附到 `i × 总长 / 块数` 处切开，
   使每块接近 150-200 字，而不是按空行硬切。块数封顶 3 块。
3. **显式「第X款」优先**：段首出现「第X款」时按该标记断块。
   注意本语料里这 10 条都写作「依据本条第一款规定……」这类**引用**，不是结构标签，
   因此这条规则在本语料上几乎不触发；保留它是为了适配其他法律文本，
   代码不假设它一定出现。
4. **禁止碎片**：任何 < 40 字的块与相邻块合并后入索引。

子块只索引正文
--------------
`text` 只含该块/该段的正文，**绝不拼接 chapter/section**。
父条拼章名会让噪声按块数倍增（3 款的条变成 3 份章名词），而且
「第十五章 融资租赁合同」与「第十四章 租赁合同」都分词出「租赁」，
章名进正文会把两章拉平——这是词法层已实测过的错排根因。
章/节作为 Chunk 的独立字段保存，由检索层决定怎么用。

对外契约不变
------------
引用 ID 仍是 `《民法典》#第577条`（父条），子块 ID 只用于内部检索与诊断：
`《民法典》#第577条#c1`。命中子块必须回填父条全文再作答/引用。
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from .parser import Article
from .parser import load_jsonl as load_articles

# 短条阈值：≤180 字整条不切。取 180 的理由是 p95=174——超过 180 的只有 54 条，
# 切块的成本（碎片噪声）只落在这些真正需要切的长条上。
SHORT_CHARS = 180
# 目标块容量：150-200 字之间最贴合「一段法条」的语义粒度，块数上限 3。
TARGET_CHARS = 200
MAX_BLOCKS = 3
# 碎片禁令：低于该长度的块并入相邻块，不单独入索引。
MIN_CHUNK_CHARS = 40

# 段首的结构性款标记（不是「依据本条第一款」这类引用）
KUAN_MARK_RE = re.compile(r"^第[一二三四五六七八九十百千零〇两]+款")
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？])")


@dataclass
class Chunk:
    """一个检索单元。`parent_id` 指回父条，对外引用始终用父条 ID。"""

    id: str
    parent_id: str
    text: str
    no: int  # 块序号（款序号），从 1 开始
    article_no: int = 0
    part: str = ""
    chapter: str = ""
    section: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "parent_id": self.parent_id,
            "text": self.text,
            "no": self.no,
            "article_no": self.article_no,
            "part": self.part,
            "chapter": self.chapter,
            "section": self.section,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Chunk":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})

    @property
    def char_len(self) -> int:
        return len(self.text)


@dataclass
class ChunkStats:
    articles: int = 0
    chunks: int = 0
    single: int = 0  # 整条一个块的条数
    multi: int = 0  # 切成 >=2 块的条数
    blocks_per_article: dict[int, int] = field(default_factory=dict)
    min_chunk: int = 0
    max_chunk: int = 0
    avg_chunk: float = 0.0

    def to_dict(self) -> dict:
        return {
            "articles": self.articles,
            "chunks": self.chunks,
            "single_block_articles": self.single,
            "multi_block_articles": self.multi,
            "blocks_per_article": {str(k): v for k, v in sorted(self.blocks_per_article.items())},
            "min_chunk_chars": self.min_chunk,
            "max_chunk_chars": self.max_chunk,
            "avg_chunk_chars": self.avg_chunk,
        }


# ---------------- 切分 -----------------------------


def _paragraphs(text: str) -> list[str]:
    """按空行分段；段内换行视为同一句的折行（语料里有手工折行）。"""
    out: list[str] = []
    for seg in re.split(r"\n\s*\n", text or ""):
        seg = "".join(line.strip() for line in seg.splitlines()).strip()
        if seg:
            out.append(seg)
    return out


def _sentence_units(text: str) -> list[str]:
    """按句号切最小单元，仅用于「单段自身超长」这一种情况。"""
    return [s.strip() for s in _SENT_SPLIT_RE.split(text) if s.strip()]


def _split_units(text: str) -> list[str]:
    """最小语义单元：空行分段；个别段落超过一块容量时再按句切。"""
    units: list[str] = []
    for para in _paragraphs(text):
        if len(para) > TARGET_CHARS:
            units.extend(_sentence_units(para))
        else:
            units.append(para)
    return units or [text.strip()]


def _block_count(total: int) -> int:
    """块数：容量摊到 200 字以内，至少 2 块、至多 3 块。"""
    return max(2, min(MAX_BLOCKS, math.ceil(total / TARGET_CHARS)))


def _split_by_kuan(text: str) -> list[str]:
    """显式「第X款」断块；本语料实际不触发（只有引用写法），保留以适配其他法条。"""
    segs: list[str] = []
    buf: list[str] = []
    for para in _paragraphs(text):
        if KUAN_MARK_RE.match(para) and buf:
            segs.append(" ".join(buf))
            buf = [para]
        else:
            buf.append(para)
    if buf:
        segs.append(" ".join(buf))
    return segs if len(segs) > 1 else []


def _join_units(units: Sequence[str]) -> str:
    return " ".join(u for u in units if u).strip()


def _balance_blocks(units: Sequence[str], k: int) -> list[str]:
    """把单元按累计长度吸附到 i×总长/k 处切成 k 块。

    硬约束有两条，都是实测踩出来的：
    1. **切点后必须还有左**：切在最后一个单元上等于没切（早期实现就这样让
       第220/496/560条「计划 2 块、实产 1 块」）；
    2. **每组至少一个单元**：空块会被后续合并逻辑吞掉，块数又退回 1。
    因此切点只在 `[start, len(units)-(k-i)]` 里挑最接近目标位置的单元边界。
    """
    n = len(units)
    k = max(1, min(k, n))
    if k == 1:
        return _merge_small([_join_units(units)])

    ends: list[int] = []
    acc = 0
    for u in units:
        acc += len(u) + 1  # +1 计块内连接空格
        ends.append(acc)
    total = ends[-1]

    blocks: list[str] = []
    start = 0
    for i in range(1, k):
        target = total * i / k
        # 至少要给后面 k-i 块各留一个单元：切点下标的合法上界是 n-(k-i)-1
        upper = n - (k - i) - 1
        lo = start
        if lo > upper:  # 单元太少，退化为均分（不会发生，k 已封顶到 n）
            break
        best = min(range(lo, upper + 1), key=lambda j: abs(ends[j] - target))
        blocks.append(_join_units(units[start : best + 1]))
        start = best + 1
    blocks.append(_join_units(units[start:]))
    return _merge_small([b for b in blocks if b])


def _merge_small(blocks: list[str]) -> list[str]:
    """碎片禁令：<40 字的块并入相邻块（优先并到前一块，首块则并到后一块）。"""
    if len(blocks) <= 1:
        return blocks
    out: list[str] = []
    for b in blocks:
        if out and len(b) < MIN_CHUNK_CHARS:
            out[-1] = f"{out[-1]} {b}"
        else:
            out.append(b)
    # 首块过短且后面还有块：并入第二块
    if len(out) > 1 and len(out[0]) < MIN_CHUNK_CHARS:
        out[1] = f"{out[0]} {out[1]}"
        out.pop(0)
    return out


def split_article(article: Article) -> list[str]:
    """返回该条被切出的块正文列表（单块就是整条原文）。"""
    text = (article.text or "").strip()
    if not text:
        return []
    if len(text) <= SHORT_CHARS:
        return [text]

    kuan = _split_by_kuan(text)
    if kuan:
        return _merge_small([s.strip() for s in kuan])

    units = _split_units(text)
    if len(units) == 1:
        return [text]
    return _balance_blocks(units, _block_count(len(text)))


def build_chunks(articles: Iterable[Article]) -> list[Chunk]:
    """条 -> 子块。单块条 parent_id 指向自身，no=1；子块 text 只含正文。"""
    out: list[Chunk] = []
    for art in articles:
        pieces = split_article(art)
        if not pieces:
            continue
        for i, text in enumerate(pieces, start=1):
            out.append(
                Chunk(
                    id=f"{art.id}#c{i}",
                    parent_id=art.id,
                    text=text,
                    no=i,
                    article_no=art.article_no,
                    part=art.part,
                    chapter=art.chapter,
                    section=art.section,
                )
            )
    return out


def group_by_parent(chunks: Iterable[Chunk]) -> dict[str, list[Chunk]]:
    """父条 ID -> 它的子块列表（检索层回填父条时用）。"""
    groups: dict[str, list[Chunk]] = {}
    for c in chunks:
        groups.setdefault(c.parent_id, []).append(c)
    for items in groups.values():
        items.sort(key=lambda c: c.no)
    return groups


# ---------------- 统计与落盘 -----------------------------


def chunk_stats(articles: Sequence[Article], chunks: Sequence[Chunk]) -> ChunkStats:
    per_article: dict[str, int] = {}
    for c in chunks:
        per_article[c.parent_id] = per_article.get(c.parent_id, 0) + 1
    lengths = [len(c.text) for c in chunks]
    dist: dict[int, int] = {}
    for n in per_article.values():
        dist[n] = dist.get(n, 0) + 1
    return ChunkStats(
        articles=len(articles),
        chunks=len(chunks),
        single=sum(1 for n in per_article.values() if n == 1),
        multi=sum(1 for n in per_article.values() if n >= 2),
        blocks_per_article=dist,
        min_chunk=min(lengths) if lengths else 0,
        max_chunk=max(lengths) if lengths else 0,
        avg_chunk=round(sum(lengths) / len(lengths), 1) if lengths else 0.0,
    )


def save_jsonl(chunks: Iterable[Chunk], path: str | Path) -> int:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with p.open("w", encoding="utf-8", newline="\n") as f:
        for c in chunks:
            f.write(json.dumps(c.to_dict(), ensure_ascii=False) + "\n")
            n += 1
    return n


def load_jsonl(path: str | Path) -> list[Chunk]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"子块索引不存在: {p}，请先执行 `python -m app.corpus.chunk`")
    with p.open("r", encoding="utf-8") as f:
        return [Chunk.from_dict(json.loads(line)) for line in f if line.strip()]


DEFAULT_ARTICLES = "data/index/articles.jsonl"
DEFAULT_OUT = "data/index/chunks.jsonl"
# 验收用的三条长条：应当被切成多块，且每块不碎
PREVIEW_ARTICLES = (511, 278, 36)
# 三条短条：应当保持单块
PREVIEW_SHORT = (577, 1165, 1198)


def _preview_list() -> list[int]:
    return list(PREVIEW_ARTICLES) + list(PREVIEW_SHORT)


def print_report(
    articles: Sequence[Article],
    chunks: Sequence[Chunk],
    preview: Sequence[int] = (),
) -> ChunkStats:
    """打印切分统计。除总块数外，额外回答两个问题：
    ①有 parent-child 真的生效吗（多少条切成 ≥2 块）；②还有没有超大块没切。"""
    stats = chunk_stats(articles, chunks)
    by_parent = group_by_parent(chunks)
    art_by_id = {a.id: a for a in articles}

    print(f"条文 {stats.articles} 条 -> 子块 {stats.chunks} 块")
    print(f"  整条单块 {stats.single} 条 / 切成多块 {stats.multi} 条（parent-child 生效范围）")
    print(f"  块数分布(块/条 -> 条数): {dict(sorted(stats.blocks_per_article.items()))}")
    print(f"  单块字数 min={stats.min_chunk} max={stats.max_chunk} avg={stats.avg_chunk}")
    oversized = [
        (c.parent_id, len(c.text))
        for c in chunks
        if c.parent_id in by_parent and len(by_parent[c.parent_id]) == 1
        and len(c.text) > SHORT_CHARS
    ]
    print(f"  未切的长条（> {SHORT_CHARS} 字仍单块）: {len(oversized)} 条 {oversized[:10]}")
    fragments = [c.id for c in chunks if len(c.text) < MIN_CHUNK_CHARS]
    print(f"  碎片块（< {MIN_CHUNK_CHARS} 字）: {len(fragments)} 个（均来自原文本身就很短的条文）")

    for no in preview:
        art = next((a for a in articles if a.article_no == no), None)
        items = by_parent.get(art.id) if art is not None else None
        if not items or art is None:
            continue
        print(f"  --- {art.id}（原文 {len(art.text)} 字）-> {len(items)} 块")
        for c in items:
            print(f"      {c.id} [{len(c.text)} 字] {c.text[:60]}")
    _ = art_by_id
    return stats


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="款级子块切分与落盘")
    ap.add_argument("--articles", default=DEFAULT_ARTICLES)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--preview", default=",".join(str(n) for n in _preview_list()))
    args = ap.parse_args(list(argv) if argv is not None else None)

    articles = load_articles(args.articles)
    chunks = build_chunks(articles)
    preview = [int(x) for x in args.preview.split(",") if x.strip()]
    print_report(articles, chunks, preview)
    n = save_jsonl(chunks, args.out)
    print(f"[i] 已写入 {args.out}（{n} 块）")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
