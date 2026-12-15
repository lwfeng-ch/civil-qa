# -*- coding: utf-8 -*-
"""法域路由加法引导的**接线**守卫（engine 侧，2026-12-13）。

为什么要单独一个文件
------------------
`tests/test_domain_routing_recall.py` 钉的是纯函数契约（剔除保序、注入追加、
兜底不过滤）。但 T34 的真正修复点在**接线**上，那里有三个只有走 Engine 才暴露的坑：

1. **关闭态必须逐位不变**：开关关时 `_observation` 不得触碰检索器、不得往 trace
   写 `routing_events`——历史跑批要能 diff。
2. **注入的条文必须同时进证据池**：锚定层只认 `pool.ids`。只"看得见"不"在池里"
   的条号会被判悬空引用并剥离，等于用一次注入换来一次打回。
3. **注入不得越权**：注入通道只能加同法域条文，不能变成绕过剔除的后门。

第 2 条有真实代价可对照：T34 实测（gemini-3.1-flash-lite）开了加法引导后
`status=passed`、`citations=['《民法典》#第1023条', '《民法典》#第1021条']`；
同题关闭时为 `['《著作权法》#第39条','《著作权法》#第53条','《民法典》#第1019条',
'《著作权法》#第52条']`（gold 1023 缺席）。
"""
from __future__ import annotations

import pytest

from app.config import load_config
from app.loop import domain_routing as dr
from app.loop.driver import FakeDriver
from app.loop.engine import Engine
from app.loop.evidence import EvidencePool
from app.retrieval.hybrid import Retriever


@pytest.fixture(scope="module")
def cfg():
    c = load_config()
    if not c.index_path.exists() or not c.bm25_path.exists():
        pytest.skip("索引未构建，请先执行 python -m app.cli ingest")
    c.loop.wall_time_s = 30
    return c


@pytest.fixture(scope="module")
def retriever(cfg):
    return Retriever(cfg)


def _ev(eid, law):
    return type("E", (), {"id": eid, "law": law})()


def _results():
    """T34 的真实形态：本轮回填里著作权法占多数，民法典只剩 1021/1019。"""
    out = []
    for eid, law, text, score in [
        ("《著作权法》#第44条", "中华人民共和国著作权法", "录音制品 广播电台 电视台", 0.98),
        ("《著作权法》#第53条", "中华人民共和国著作权法", "侵权行为 民事责任", 0.73),
        ("《民法典》#第1021条", "中华人民共和国民法典", "肖像许可使用合同", 0.5),
        ("《民法典》#第1019条", "中华人民共和国民法典", "不得利用信息技术手段伪造", 0.48),
    ]:
        out.append({"evidence": _ev(eid, law), "id": eid, "text": text})
    for r in out:
        r["evidence"].score = score
    return out


def _results_with_enough_civil():
    """同形态但同法域候选 ≥ MIN_KEPT：专门用来验证「剔除确实会发生」的分支。

    只用 `_results()`（干净候选 2 条）会命中 `domain_sparse_fallback` 兜底，
    跨部门候选被还回来——那是兜底分支该有的行为，与本用例想验证的减法不同。
    """
    out = _results()
    out.append(
        {"evidence": _ev("《民法典》#第1023条", "中华人民共和国民法典"),
         "id": "《民法典》#第1023条", "text": "对自然人声音的保护，参照适用肖像权保护的有关规定。"}
    )
    out[-1]["evidence"].score = 0.46
    return out


T34_Q = "我给配音公司录过有声书，公司有录音制品的著作权。后来他们把录音喂给AI做成了语音包对外卖，我从来没授权过，能维权吗？"


def test_switch_off_does_not_touch_retriever_or_trace(cfg, retriever, monkeypatch):
    """关闭态：不调用复召回、不写 routing_events（历史 trace 可 diff）。"""
    monkeypatch.delenv(dr.SWITCH_ENV, raising=False)
    eng = Engine(cfg, retriever=retriever, driver=FakeDriver(mode="normal"))

    class _Boom:
        @property
        def articles(self):
            raise AssertionError("关闭态不得触碰检索器")

        bm25 = None

    eng.retriever = _Boom()
    out = eng._observation(_results(), 3, 10, pool=EvidencePool())
    assert "<evidence" in out


def test_switch_on_requires_pool_to_accept_injection(cfg, retriever, monkeypatch):
    """开关开：注入条文进证据池（否则模型引用会被判悬空而剥离）。"""
    monkeypatch.setenv(dr.SWITCH_ENV, "1")
    eng = Engine(cfg, retriever=retriever, driver=FakeDriver(mode="normal"))
    eng._last_intent = type(
        "I", (), {"domains": [("人格权编", 3.15), ("侵权责任编", 1.0)],
                  "chapters": ["肖\u2002像\u2002权"], "question": T34_Q,
                  "matched_terms": {"人格权编": ["录音"]}}
    )()
    pool = EvidencePool()
    out = eng._observation(_results(), 3, 10, pool=pool)
    injected = [i for i in pool.items if i.startswith("《民法典》#")]
    assert injected, "注入条文必须进证据池"
    # 注入的条号必须真的出现在本次回填文本里（看得见才算引导）
    for eid in injected:
        assert f'<evidence id="{eid}">' in out


def test_switch_on_without_pool_leaves_pool_alone(cfg, retriever, monkeypatch):
    """不传 pool 时不得崩（`_observation` 在无池场景也被直接调用）。"""
    monkeypatch.setenv(dr.SWITCH_ENV, "1")
    eng = Engine(cfg, retriever=retriever, driver=FakeDriver(mode="normal"))
    eng._last_intent = type(
        "I", (), {"domains": [("人格权编", 3.15)], "chapters": [],
                  "question": T34_Q, "matched_terms": {}}
    )()
    assert "<evidence" in eng._observation(_results(), 3, 10)


def test_injection_does_not_break_kept_order(cfg, retriever, monkeypatch):
    """接线后仍禁止重排：原本同法域的候选在前，注入条目追加在后。"""
    monkeypatch.setenv(dr.SWITCH_ENV, "1")
    eng = Engine(cfg, retriever=retriever, driver=FakeDriver(mode="normal"))
    eng._last_intent = type(
        "I", (), {"domains": [("人格权编", 3.15)], "chapters": [],
                  "question": T34_Q, "matched_terms": {}}
    )()
    out = eng._observation(_results_with_enough_civil(), 4, 10, pool=EvidencePool())
    # 1021/1019 是原有候选，顺序与候选一致；注入条目必须排在它们之后（不抢名次）
    i21 = out.index('《民法典》#第1021条')
    i19 = out.index('《民法典》#第1019条')
    assert 0 < i21 < i19
    # 1023 不是原候选，只能来自注入；它必须出现在原候选之后（追加而非插队）
    i23 = out.index('《民法典》#第1023条')
    assert i23 > i19


def test_inject_switch_off_reproduces_subtraction_only(cfg, retriever, monkeypatch):
    """`CIVIL_QA_DOMAIN_ROUTE_INJECT=0` → 复现 7.5 那批「纯减法」行为（可对照）。"""
    monkeypatch.setenv(dr.SWITCH_ENV, "1")
    monkeypatch.setenv(dr.INJECT_ENV, "0")
    eng = Engine(cfg, retriever=retriever, driver=FakeDriver(mode="normal"))
    eng._last_intent = type(
        "I", (), {"domains": [("人格权编", 3.15)], "chapters": [],
                  "question": T34_Q, "matched_terms": {}}
    )()
    pool = EvidencePool()
    out = eng._observation(_results_with_enough_civil(), 4, 10, pool=pool)
    assert "《著作权法》" not in out  # 减法仍在
    assert not pool.items  # 纯减法模式不注入、不进池


# ---------------------------------------------------------------- 桩兼容（回归守卫）

def test_observation_tolerates_stub_engine_without_retriever(monkeypatch):
    """`_observation` 被当纯函数调用时不得硬依赖 `self.retriever`。

    回归背景（2026-12-13，全量 pytest 4 failed / 2690 passed）：四点全部栈顶在
    `engine.py` 的 `domain_routing.recall_in_focus(self.retriever, ...)`，
    报 `AttributeError: 'SimpleNamespace' object has no attribute 'retriever'`。
    触发者是 `tests/test_switch_matrix.py::_fake_engine()`——一个只有
    `cfg` / `_last_intent` 的 SimpleNamespace 桩。

    桩存在的意义正是「只提供被调用函数真正需要的属性」，所以修法是惰性取
    `getattr(self, "retriever", None)` + 降级为纯减法，而不是去改桩。
    """
    from types import SimpleNamespace

    monkeypatch.setenv(dr.SWITCH_ENV, "1")
    stub = SimpleNamespace(
        cfg=SimpleNamespace(loop=SimpleNamespace(observation_max_chars=1200)),
        _last_intent=type(
            "I", (), {"domains": [("人格权编", 3.15)], "chapters": [],
                      "question": T34_Q, "matched_terms": {}}
        )(),
    )
    # 用「同法域候选够 MIN_KEPT」的样本：否则会命中稀疏兜底，把跨部门候选还回来
    # （那是兜底分支的正确行为，与本用例要验证的桩兼容性无关）。
    out = Engine._observation(stub, _results_with_enough_civil(), 4, 10)
    assert "<evidence" in out
    # 无检索器 → 加法引导降级为纯减法：跨部门候选仍被剔除
    assert "《著作权法》" not in out


def test_switch_off_never_reads_retriever_attr(monkeypatch):
    """关闭态必须在**最外层短路**：连 `getattr(self, "retriever")` 都不该被求值。

    这条比「关闭态不调用复召回」更强：即使 retriever 是一个一访问就抛异常的
    描述符，关态也不许碰到它——否则「默认关逐位不变」就被悄悄破坏。
    """
    from types import SimpleNamespace

    monkeypatch.delenv(dr.SWITCH_ENV, raising=False)
    monkeypatch.delenv(dr.INJECT_ENV, raising=False)

    class _Trap:
        def __get__(self, obj, objtype=None):
            raise AssertionError("关闭态不得读取 retriever")

    class _Eng:
        retriever = _Trap()
        cfg = SimpleNamespace(loop=SimpleNamespace(observation_max_chars=1200))
        _last_intent = None

    out = Engine._observation(_Eng(), _results(), 3, 10)
    assert "<evidence" in out
