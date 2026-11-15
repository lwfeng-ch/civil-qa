# -*- coding: utf-8 -*-
"""传输失败与协议失败必须分开归因。

背景（2026-11-15 实测，reports/预注册-传输失败分离-2026-11-15.md）
----------------------------------------------------------------
引擎原来只看 `decision.valid` 一个布尔位，于是「端点数次 429 后放弃」被当成
「模型连续 2 次写非法 JSON」，触发 `gate:protocol_failure` 把整题判死。

全量 100 题 JSON 模式的实测：
  - JSON 语法非法率已降到 0.00%（0/329）
  - 但 `gate:protocol_failure` 仍有 10 次
  - trace 分类：窗口内 59 次非法决策 = **58 次 HTTP 429 + 1 次 5xx + 0 次语法错误**

即那 10 次「协议失败」全是限流被误计。本文件守两条：
  1. `transport_error=True` **不得**累加 `invalid_decisions`、不得触发 `protocol_failure`；
  2. 默认（`transport_error=False`）行为与改动前完全一致——反事实核心。
"""
from __future__ import annotations

from app.loop.gates import LoopState
from app.loop.protocol import Decision


# ---------------------------------------------------------------- 字段默认值


def test_transport_error_defaults_false() -> None:
    """默认必须是 False：既有代码不读这个字段，行为不能变。"""
    assert Decision("submit_plan").transport_error is False


def test_valid_decision_has_no_transport_error() -> None:
    d = Decision("submit_answer", {"answer": "x"})
    assert d.valid is True
    assert d.transport_error is False


# ---------------------------------------------------------------- 状态分离


def test_loop_state_has_separate_counters() -> None:
    """两个计数器必须独立存在——共用一个会让归因再次落错层。"""
    s = LoopState()
    assert s.invalid_decisions == 0
    assert s.transport_failures == 0
    # 修改一个不影响另一个
    s.transport_failures = 2
    assert s.invalid_decisions == 0


def test_counters_are_independent() -> None:
    s = LoopState()
    s.invalid_decisions = 1
    s.transport_failures = 3
    assert (s.invalid_decisions, s.transport_failures) == (1, 3)


# ---------------------------------------------------------------- 引擎分流


def _drive_with_decisions(decisions: list[Decision]):
    """用脚本化 driver 跑引擎，收集事件与最终 gate。

    用真实的 `Engine.run(question, trace_dir=..., trace_source="test")` 签名
    （见 tests/test_engine.py 的既有用法）。trace_source 必须是 test，
    否则每次 pytest 都会往真实轨迹里灌重复样本，污染通过率统计。
    """
    from app.config import load_config
    from app.loop.engine import Engine

    class _Driver:
        """前几次返回给定决策，之后一直返回 submit_answer，避免无限循环。"""

        def __init__(self) -> None:
            self.i = 0

        def decide(self, messages, runtime):
            if self.i < len(decisions):
                d = decisions[self.i]
                self.i += 1
                return d
            return Decision("submit_answer",
                            {"answer": '依据<ref id="《民法典》#第577条"/>，可以主张相应权利。'})

    cfg = load_config()
    cfg.loop.max_turns = 6
    cfg.loop.wall_time_s = 30
    result = Engine(cfg, driver=_Driver()).run(
        "公司拖欠工资能依民法典起诉吗？", trace_dir="logs/test", trace_source="test"
    )
    events = list(getattr(result, "events", []) or [])
    return result, events


def _gates(result) -> list[str]:
    """从结果的 checks 里取 gate 名。"""
    out: list[str] = []
    for c in getattr(result, "checks", []) or []:
        s = str(c)
        if s.startswith("gate:"):
            out.append(s.split(":", 1)[1])
    return out


def test_transport_errors_do_not_trigger_protocol_failure() -> None:
    """连续 3 次传输失败 → 归因 transport_failure，绝不落 protocol_failure。"""
    bad = Decision("", {}, "", valid=False, error="模型调用失败: HTTP 429: rate limited",
                   transport_error=True)
    result, events = _drive_with_decisions([bad] * 5)
    gates = _gates(result)
    assert "protocol_failure" not in gates, f"传输失败被误判成协议失败：{gates}"
    assert "transport_failure" in gates, f"未归因到 transport_failure：{gates}"


def test_protocol_errors_still_trigger_protocol_failure() -> None:
    """模型真写坏 JSON 时，仍走原来的 protocol_failure（行为不变）。"""
    bad = Decision("", {}, "{oops", valid=False, error="JSON 解析失败: Expecting value")
    result, events = _drive_with_decisions([bad] * 5)
    gates = _gates(result)
    assert "protocol_failure" in gates, f"协议失败未被触发：{gates}"
    assert "transport_failure" not in gates


def test_recovered_transport_error_does_not_kill_question() -> None:
    """只失败 2 次（<3 阈值）后恢复 → 该题仍应能完成，不被判死。

    这是本改动的**目的**：限流抖动不该让整题不给答案。
    """
    bad = Decision("", {}, "", valid=False, error="HTTP 429", transport_error=True)
    good_plan = Decision("submit_plan", {"queries": ["拖欠工资 民法典"]})
    result, _ = _drive_with_decisions([bad, bad, good_plan])
    gates = _gates(result)
    assert "transport_failure" not in gates
    assert "protocol_failure" not in gates


def test_transport_threshold_is_wider_than_protocol() -> None:
    """传输失败给 3 次机会（含退避），协议失败仍是 2 次——阈值必须不同。"""
    import inspect

    import app.loop.engine as E

    src = inspect.getsource(E.Engine)
    assert "state.transport_failures >= 3" in src
    assert "state.invalid_decisions >= 2" in src
