"""款级子块切分的单元测试。

三条硬约束（都来自实测，不是偏好）：
1. 短条不切 —— 90% 的条文 ≤180 字，切了只会产碎片；
2. 长条才切，且每块 ≥40 字 —— 碎片单独 embed 会丢上下文；
3. 子块 text 只含正文，**不带 chapter/section** —— 否则章名噪声按块数倍增。
"""
from pathlib import Path

import pytest

from app.corpus.chunk import (
    MAX_BLOCKS,
    MIN_CHUNK_CHARS,
    SHORT_CHARS,
    Chunk,
    build_chunks,
    chunk_stats,
    group_by_parent,
    load_jsonl,
    split_article,
)
from app.corpus.parser import Article, parse_dir

RAW = Path(__file__).resolve().parent.parent / "data" / "raw" / "minfadian"


@pytest.fixture(scope="module")
def articles():
    return parse_dir(RAW, "中华人民共和国民法典", "民法典", "2021-01-01")


@pytest.fixture(scope="module")
def chunks(articles):
    return build_chunks(articles)


def _by_no(articles, chunks, no: int) -> list[Chunk]:
    art = next(a for a in articles if a.article_no == no)
    return group_by_parent(chunks)[art.id]


# ---------------- 基本结构 ----------------


def test_chunk_id_and_parent_id_format(articles, chunks):
    for c in chunks[:5]:
        assert c.id == f"{c.parent_id}#c{c.no}"
        assert c.parent_id.startswith("《民法典》#第")
        assert c.parent_id.endswith("条")


def test_parent_id_is_article_id(articles, chunks):
    """parent_id 必须是父条对外 ID（《民法典》#第577条），不是另一个块 ID。"""
    article_ids = {a.id for a in articles}
    assert {c.parent_id for c in chunks} == article_ids


def test_chunk_no_starts_at_one_and_is_contiguous(chunks):
    for items in group_by_parent(chunks).values():
        assert [c.no for c in items] == list(range(1, len(items) + 1))


def test_every_article_has_at_least_one_chunk(articles, chunks):
    groups = group_by_parent(chunks)
    for a in articles:
        assert a.id in groups and len(groups[a.id]) >= 1


def test_total_chunk_count_in_expected_range(articles, chunks):
    """验收区间：1300-1600。短条整条不切，只有长条会被切成 2-3 块。

    若跑出 >2000，说明切分退化成了「按段落硬切」，碎片会污染检索。
    """
    assert 1300 <= len(chunks) <= 1600, f"子块总数 {len(chunks)} 越界"


# ---------------- 短条不切 ----------------


@pytest.mark.parametrize("no", [577, 1165, 1198])
def test_short_article_is_single_chunk(articles, chunks, no):
    """577/1165/1198 实测都是短条（54/68/171 字），必须保持单块。"""
    items = _by_no(articles, chunks, no)
    assert len(items) == 1
    assert items[0].id == f"《民法典》#第{no}条#c1"


def test_all_short_articles_are_not_split(articles, chunks):
    groups = group_by_parent(chunks)
    for a in articles:
        if len(a.text) <= SHORT_CHARS:
            assert len(groups[a.id]) == 1, f"短条第{a.article_no}条（{len(a.text)} 字）被切开了"


def test_short_article_text_is_verbatim(articles, chunks):
    """短条不切时 text 必须与原文逐字一致（不能顺手改标点或拼接）。"""
    groups = group_by_parent(chunks)
    for a in articles:
        if len(a.text) <= SHORT_CHARS:
            assert groups[a.id][0].text == a.text


# ---------------- 长条切多块 ----------------


def test_long_articles_are_split(articles, chunks):
    """>180 字的长条文必须真的切成多块。

    早期实现的 bug：切点落在最后一个单元上，结果「计划 2 块、实产 1 块」，
    总数看起来合理但切分没发生。这里用「绝大多数长条被切开」把该缺陷钉住。
    """
    groups = group_by_parent(chunks)
    longs = [a for a in articles if len(a.text) > SHORT_CHARS]
    assert longs, "语料里应有长条文"
    split = [a for a in longs if len(groups[a.id]) >= 2]
    assert len(split) >= len(longs) - 2, (
        f"仅 {len(split)}/{len(longs)} 条长文被切开；未切: "
        f"{[a.article_no for a in longs if len(groups[a.id]) == 1]}"
    )


@pytest.mark.parametrize("no", [511, 278, 36])
def test_named_long_articles_split_into_multiple_chunks(articles, chunks, no):
    items = _by_no(articles, chunks, no)
    assert len(items) >= 2, f"第{no}条应被切成多块，实际 {len(items)}"


def test_block_count_capped(articles, chunks):
    groups = group_by_parent(chunks)
    assert max(len(v) for v in groups.values()) <= MAX_BLOCKS


def test_chunks_reconstruct_article_content(articles, chunks):
    """切分不能丢字：拼回子块后，原文的每个非标点字符都还在。"""
    import re

    groups = group_by_parent(chunks)
    drop = re.compile(r"[^\u4e00-\u9fff0-9A-Za-z]")
    for a in articles:
        if len(a.text) <= SHORT_CHARS:
            continue
        joined = "".join(c.text for c in groups[a.id])
        assert drop.sub("", a.text) == drop.sub("", joined), f"第{a.article_no}条切分丢字"


# ---------------- 无碎片 ----------------


def test_no_fragment_chunks_from_split_articles(articles, chunks):
    """由切分产生的块都必须 ≥40 字；原文本身 <40 字的短条整条是一个块，不计入。"""
    groups = group_by_parent(chunks)
    short_origin, fragments = set(), []
    for a in articles:
        if len(a.text) <= SHORT_CHARS:
            short_origin.add(a.id)
        else:
            for c in groups[a.id]:
                if len(c.text) < MIN_CHUNK_CHARS:
                    fragments.append(c.id)
    assert fragments == [], f"切分产生了碎片块: {fragments}"


def test_max_chunk_size_reasonable(chunks):
    """单块不应远超目标容量（150-200 字），否则等于没切。"""
    assert max(len(c.text) for c in chunks) <= SHORT_CHARS + 40


# ---------------- 章名不进 text ----------------


def test_chunk_text_excludes_chapter_and_section(articles, chunks):
    """子块 text 只含正文。章名进 text 会让噪声按块数倍增，且融资租赁/租赁两章拉平。

    「附则」这类条目本身没有章名，所以只对确实有章名的子块断言。
    """
    checked = 0
    for c in chunks:
        if not c.chapter:
            continue
        checked += 1
        assert c.chapter not in c.text, f"{c.id} 的 text 混入了章名"
    assert checked > 1200, f"应有绝大多数子块带章名，实际 {checked}"


def test_chunk_carries_hierarchy_fields(articles, chunks):
    """章/节作为独立字段保留——检索层要能拿到，但不能混进 text。"""
    art = next(a for a in articles if a.article_no == 577)
    c = next(x for x in chunks if x.parent_id == art.id)
    assert c.part == art.part
    assert c.chapter == art.chapter
    assert c.section == art.section


# ---------------- 统计与落盘 ----------------


def test_chunk_stats_matches_chunks(articles, chunks):
    s = chunk_stats(articles, chunks)
    assert s.articles == 1260
    assert s.chunks == len(chunks)
    assert s.single + s.multi == s.articles
    assert s.multi == sum(1 for v in group_by_parent(chunks).values() if len(v) >= 2)
    assert s.min_chunk >= 1
    assert s.max_chunk <= SHORT_CHARS + 40


def test_stats_to_dict_is_json_serialisable(articles, chunks):
    import json

    s = chunk_stats(articles, chunks)
    json.dumps(s.to_dict(), ensure_ascii=False)


def test_saved_chunks_jsonl_roundtrip(tmp_path, chunks):
    from app.corpus.chunk import save_jsonl

    p = tmp_path / "chunks.jsonl"
    n = save_jsonl(chunks, p)
    assert n == len(chunks)
    loaded = load_jsonl(p)
    assert len(loaded) == len(chunks)
    assert loaded[0].to_dict() == chunks[0].to_dict()


# ---------------- 显式款标记的处理 ----------------


def test_explicit_kuan_marker_splits_on_marker():
    """段首「第X款」应作为结构标签切块（本语料只有引用写法，故用构造样本验证）。"""
    art = Article(
        law="中华人民共和国民法典",
        law_abbr="民法典",
        article_no=9999,
        article_no_cn="第X条",
        text=(
            "第一款的正文，这里故意写长一点以便超过短条阈值。" * 3
            + "\n\n"
            + "第二款的正文，同样写长一些，用来验证按款标记断块是否会生效。" * 3
            + "\n\n"
            + "第三款的正文，再写长一些，确保整条远超短条阈值。" * 3
        ),
    )
    pieces = split_article(art)
    assert len(pieces) >= 2
    # 断块后每块仍要 ≥40 字（碎片禁令同样适用于款级切分）
    assert min(len(p) for p in pieces) >= MIN_CHUNK_CHARS


def test_split_article_returns_original_when_empty():
    art = Article(law="x", law_abbr="y", article_no=1, article_no_cn="第一条", text="")
    assert split_article(art) == []
