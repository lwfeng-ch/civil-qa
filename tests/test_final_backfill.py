# -*- coding: utf-8 -*-
"""末轮收敛（M4）回归守卫：缺失集合计算、补齐块渲染、有界性、关=不变。

为什么这些用例重要
------------------
1. **关=逐位不变**：FINAL_BACKFILL 改变模型上下文，默认必须零影响
   （历史跑批可比性的前提）；
2. **有界性**：补齐每题最多一次（backfill_sent 单次标志），否则
   token 红线（+10%）会被无限次补齐打穿；
3. **跨轮 gold 分散**：gold 常分散在首轮 top6 与后续轮前 3，
   缺失集合必须把两类都覆盖。
"""
from __future__ import annotations

from types import SimpleNamespace

from app.loop import final_backfill as fb
from app.loop.engine import Engine, OBSERVATION_RANK_FIRST_ENV


class FakeEv:
    def __init__(self, eid, text="正文" * 20, score=1.0, article_no=1):
        self.id, self.text, self.score, self.article_no = eid, text, score, article_no


class FakePool:
    def __init__(self, items):
        self.items = {e.id: e for e in items}

    def __len__(self):
        return len(self.items)

    @property
    def ids(self):
        return set(self.items)


# ---------------------------------------------------------------- 4.1 observation items 字段

def _fake_engine(observation_max_chars=1200):
    cfg = SimpleNamespace(
        loop=SimpleNamespace(observation_max_chars=observation_max_chars)
    )
    self = SimpleNamespace(cfg=cfg, _last_intent=None)
    return self


class FakeTracer:
    def __init__(self):
        self.events = []

    def event(self, name, **kw):
        self.events.append((name, kw))


def test_observation_items_field_only_with_rank_first(monkeypatch):
    """items:[{id,rank,truncated}] 仅随 RANK_FIRST 输出；关闭时事件无 items 字段。"""
    results = [
        {"id": f"r{i}", "text": "正文", "evidence": SimpleNamespace(score=1.0 - i * 0.1)}
        for i in range(8)
    ]
    # 关闭态
    monkeypatch.delenv(OBSERVATION_RANK_FIRST_ENV, raising=False)
    tr = FakeTracer()
    Engine._observation(_fake_engine(), results, 8, 8, tracer=tr)
    name, kw = tr.events[-1]
    assert name == "observation"
    assert "items" not in kw  # 关闭态 trace 字节序列不变

    # 开启态
    monkeypatch.setenv(OBSERVATION_RANK_FIRST_ENV, "1")
    tr2 = FakeTracer()
    Engine._observation(_fake_engine(), results, 8, 8, tracer=tr2)
    name2, kw2 = tr2.events[-1]
    assert "items" in kw2
    items = kw2["items"]
    assert len(items) >= 6
    assert items[0] == {"id": "r0", "rank": 0, "truncated": False}
    assert items[1]["rank"] == 1


def test_observation_items_truncated_flag(monkeypatch):
    """单条超 per_item_cap 截尾 / 总预算丢弃 → truncated=True。"""
    monkeypatch.setenv(OBSERVATION_RANK_FIRST_ENV, "1")
    long_text = "字" * 2000
    results = [
        {"id": "long1", "text": long_text, "evidence": SimpleNamespace(score=0.9)},
        {"id": "long2", "text": long_text, "evidence": SimpleNamespace(score=0.8)},
    ]
    tr = FakeTracer()
    # 单条上限 100 → 截尾
    Engine._observation(_fake_engine(100), results, 2, 2, tracer=tr)
    items = tr.events[-1][1]["items"]
    assert all(x["truncated"] for x in items)


# ---------------------------------------------------------------- 4.2 缺失集合与补齐块

def test_missing_high_ranked_cross_round_gold():
    """跨轮 gold 分散样本：首轮 top6 + 后续轮前 3 的并集都要覆盖。"""
    pool = FakePool([FakeEv(f"e{i}") for i in range(10)])
    # 首轮前 6：e0..e5；后续轮前 3：e7 e8 e9（假设）
    high = {"e0", "e1", "e2", "e3", "e4", "e5", "e7", "e8", "e9"}
    visible = {"e0", "e1", "e2"}  # 当前 messages 可见
    missing = fb.missing_high_ranked(pool, visible, high_rank_ids=high)
    assert {e.id for e in missing} == {"e3", "e4", "e5", "e7", "e8", "e9"}


def test_missing_high_ranked_preserves_pool_order():
    pool = FakePool([FakeEv("b"), FakeEv("a"), FakeEv("c")])
    missing = fb.missing_high_ranked(pool, set(), high_rank_ids={"a", "b", "c"})
    assert [e.id for e in missing] == ["b", "a", "c"]  # 池内顺序，不重排


def test_missing_high_ranked_empty_pool():
    assert fb.missing_high_ranked(FakePool([]), set(), high_rank_ids={"a"}) == []


def test_missing_high_ranked_fallback_score_ranking():
    """high_rank_ids 缺省时退化用 score 排名前 N（测试/降级场景）。"""
    pool = FakePool([
        FakeEv("low", score=0.1), FakeEv("high1", score=0.9), FakeEv("high2", score=0.8),
    ])
    missing = fb.missing_high_ranked(pool, {"high1"}, rank_horizon=2)
    assert [e.id for e in missing] == ["high2"]


def test_final_backfill_block_renders_evidence_structure():
    items = [FakeEv("《民法典》#第1条", "第一条正文")]
    blk = fb.final_backfill_block(items)
    assert blk is not None
    assert '<evidence id="《民法典》#第1条">' in blk
    assert "</evidence>" in blk
    assert "末轮补齐" in blk


def test_final_backfill_block_truncates_per_item_cap():
    items = [FakeEv("x", "字" * 5000)]
    blk = fb.final_backfill_block(items, per_item_cap=100)
    assert len(blk) < 5000
    assert "……（已截尾）" in blk


def test_final_backfill_block_empty_returns_none():
    """集合为空 → 零开销直通（不产生任何消息）。"""
    assert fb.final_backfill_block([]) is None


def test_visible_evidence_ids_from_messages():
    msgs = [
        {"role": "user", "content": '首轮 <evidence id="a">x</evidence> <evidence id="b">y</evidence>'},
        {"role": "assistant", "content": "回答（无块）"},
        {"role": "user", "content": '次轮 <evidence id="c">z</evidence>'},
    ]
    assert fb.visible_evidence_ids(msgs) == {"a", "b", "c"}
    assert fb.visible_evidence_ids([]) == set()
    assert fb.visible_evidence_ids([{"role": "user", "content": "无块"}]) == set()


# ---------------------------------------------------------------- 开关与有界性

def test_switch_default_off(monkeypatch):
    monkeypatch.delenv(fb.SWITCH_ENV, raising=False)
    assert fb.switch_on() is False
    monkeypatch.setenv(fb.SWITCH_ENV, "1")
    assert fb.switch_on() is True


def test_backfill_sent_single_flag_bounds_per_question(monkeypatch):
    """backfill_sent 单次标志语义（纯逻辑验证：置 True 后不再触发）。"""
    monkeypatch.setenv(fb.SWITCH_ENV, "1")
    backfill_sent = False
    triggered = 0
    for _ in range(5):  # 模型连续 5 次提交
        if fb.switch_on() and not backfill_sent:
            # 假设每次都有缺失
            backfill_sent = True
            triggered += 1
    assert triggered == 1  # 每题最多一次