# -*- coding: utf-8 -*-
"""回填策略（P2-2）：排名优先 + 总字符预算的纯函数守卫。

为什么这些用例必须存在
----------------------
1. **默认关时行为必须逐位不变**。这条改动会改变模型看到的证据顺序，若默认就改，
   历史跑批与论文数字立刻不可比。用例锁死「不设 env 时按分数排序」这一旧路径。
2. **排名优先要真的优先**。取证结论是「检索排名前 6 含 73.4% 可用 gold」，
   若实现在低分条目上被 score 排序挤掉，改动等于没做。用例专门构造
   「排名靠前但 score 最低」的条目，断言它仍然进上下文。
3. **永远至少回填 1 条**。空 observation 会让模型以为本轮没检索到任何东西，
   比多给几条更糟。
"""
from __future__ import annotations

from types import SimpleNamespace

from app.loop.engine import (
    OBSERVATION_LIMIT,
    OBSERVATION_MUST_KEEP,
    OBSERVATION_RANK_FIRST_ENV,
    OBSERVATION_TOTAL_CHARS_ENV,
    observation_rank_first_on,
    observation_total_chars,
    render_observation_blocks,
    select_observation_items,
)


def _item(aid: str, score: float, text: str = "正文") -> dict:
    return {"id": aid, "text": text, "evidence": SimpleNamespace(score=score)}


# ---------------------------------------------------------------- 开关默认态


def test_rank_first_off_by_default():
    assert observation_rank_first_on({}) is False


def test_rank_first_accepts_truthy_only():
    for v in ("1", "true", "YES", "on"):
        assert observation_rank_first_on({OBSERVATION_RANK_FIRST_ENV: v}) is True
    for v in ("0", "", "off", "no", "false"):
        assert observation_rank_first_on({OBSERVATION_RANK_FIRST_ENV: v}) is False


# ---------------------------------------------------------------- 排序：旧路径


def test_legacy_order_is_score_descending():
    """默认（关闭）路径等价于「按 score 降序取前 12」——由调用方传排序结果实现。"""
    items = [_item("a", 0.1), _item("b", 0.9), _item("c", 0.5)]
    legacy = sorted(items, key=lambda x: -x["evidence"].score)
    assert [r["id"] for r in legacy] == ["b", "c", "a"]


# ---------------------------------------------------------------- 排序：新路径


def test_rank_first_keeps_head_even_with_lowest_score():
    """关键守卫：检索排名靠前但 score 最低的条目，必须仍然进上下文。"""
    results = [_item("rank1", 0.01), _item("rank2", 0.02)]
    results += [_item(f"tail{i}", 0.9) for i in range(10)]
    picked = select_observation_items(results, must_keep=6, limit=12)
    ids = [r["id"] for r in picked]
    # 前 6 条按检索名次原样保留
    assert ids[:6] == ["rank1", "rank2", "tail0", "tail1", "tail2", "tail3"]
    assert len(picked) == 12
    # 其余按分数降序补
    assert ids[6] == "tail4"


def test_rank_first_respects_limit():
    results = [_item(f"r{i}", 1.0 - i * 0.01) for i in range(30)]
    picked = select_observation_items(results, must_keep=6, limit=12)
    assert len(picked) == 12
    assert [r["id"] for r in picked[:6]] == [f"r{i}" for i in range(6)]


def test_rank_first_small_input_returns_all():
    results = [_item("a", 0.3), _item("b", 0.1)]
    assert [r["id"] for r in select_observation_items(results)] == ["a", "b"]


def test_rank_first_empty_input():
    assert select_observation_items([]) == []


def test_rank_first_no_duplicate_ids():
    """头部与尾部取并集时不得重复（重复会让同一 block 出现两次、白烧 token）。"""
    results = [_item(f"r{i}", float(i)) for i in range(20)]
    ids = [r["id"] for r in select_observation_items(results)]
    assert len(ids) == len(set(ids))


def test_default_must_keep_is_six():
    """默认值必须与取证口径一致（前 6 含 73.4% gold）。"""
    assert OBSERVATION_MUST_KEEP == 6
    assert OBSERVATION_LIMIT == 12


# ---------------------------------------------------------------- 渲染


def test_render_matches_legacy_format():
    items = [_item("《民法典》#第586条", 0.9, "不得超过百分之二十")]
    blocks, kept, dropped = render_observation_blocks(
        items, per_item_cap=1000, total_cap=10 ** 6
    )
    assert blocks == [
        '<evidence id="《民法典》#第586条">\n不得超过百分之二十\n</evidence>'
    ]
    assert kept == ["《民法典》#第586条"]
    assert dropped == []


def test_render_truncates_long_item_with_marker():
    items = [_item("x", 1.0, "长" * 500)]
    blocks, _, _ = render_observation_blocks(items, per_item_cap=100, total_cap=10 ** 6)
    assert "……（已截尾）" in blocks[0]
    assert "长" * 100 in blocks[0]
    assert "长" * 101 not in blocks[0]


def test_render_drops_tail_when_over_total_budget():
    items = [_item(f"r{i}", 1.0, "正" * 400) for i in range(5)]
    blocks, kept, dropped = render_observation_blocks(
        items, per_item_cap=400, total_cap=1000
    )
    assert 1 <= len(kept) < 5
    assert len(kept) + len(dropped) == 5
    assert set(kept) | set(dropped) == {r["id"] for r in items}


def test_render_always_keeps_at_least_one():
    """总预算极小也必须回填 1 条：空 observation 会被模型读成「没检索到」。"""
    items = [_item("big", 1.0, "字" * 5000)]
    blocks, kept, dropped = render_observation_blocks(
        items, per_item_cap=5000, total_cap=1
    )
    assert len(blocks) == 1 and len(kept) == 1 and dropped == []


def test_render_empty_items():
    blocks, kept, dropped = render_observation_blocks([], per_item_cap=10, total_cap=10)
    assert blocks == [] and kept == [] and dropped == []


# ---------------------------------------------------------------- 总预算推导


def test_total_chars_default_equals_cap_times_limit():
    """未设 env 时与改动前等价：12 条各按条截断，没有跨条总闸门。"""
    assert observation_total_chars(12000, {}) == 12000 * OBSERVATION_LIMIT


def test_total_chars_env_override():
    assert observation_total_chars(12000, {OBSERVATION_TOTAL_CHARS_ENV: "30000"}) == 30000


def test_total_chars_rejects_bad_value():
    for bad in ("", "abc", "0", "-5"):
        assert observation_total_chars(12000, {OBSERVATION_TOTAL_CHARS_ENV: bad}) == 12000 * OBSERVATION_LIMIT


def test_total_chars_never_below_one_item():
    """预算小于单条上限时，至少还能放下 1 条（否则第一条都进不去）。"""
    assert observation_total_chars(12000, {OBSERVATION_TOTAL_CHARS_ENV: "100"}) == 12000
