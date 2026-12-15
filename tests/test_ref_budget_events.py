# -*- coding: utf-8 -*-
"""引用预算事件聚合器（M5b）回归守卫：时序正确性、向后兼容、只读性。

覆盖 tasks.md 5.6 的验收条件：
- 构造含「冲突触发→指引下发→重试→收敛」的 trace → 序列时序正确；
- 历史 trace（事件缺失）产出空序列不报错；
- 聚合为只读操作（不改输入 rows/事件）。
"""
from __future__ import annotations

import copy

from app.loop.ref_budget import RefBudgetEvent, collect_ref_budget_events


def _trace_conflict_to_converged():
    return [
        {"event": "verify", "session": "T35", "attempt": 1, "status": "retry",
         "checks": ["refs:7", "too_many_refs:7"]},
        {"event": "repair_plan", "session": "T35", "turn": 1, "defects": ["over_cite"]},
        {"event": "verify", "session": "T35", "attempt": 2, "status": "retry",
         "checks": ["refs:6"]},
        {"event": "verify", "session": "T35", "attempt": 3, "status": "pass",
         "checks": ["refs:5"]},
    ]


def test_conflict_to_converged_sequence():
    events = collect_ref_budget_events(_trace_conflict_to_converged())
    kinds = [e.kind for e in events]
    assert kinds == ["conflict", "guidance", "retry", "retry", "final"]
    # conflict payload 含引用数
    assert events[0].payload["refs"] == "7"
    assert events[0].case_id == "T35"
    # final：收敛形态
    assert events[-1].payload["form"] == "converged"


def test_conflict_to_retry_exhausted_final():
    """终局形态：重试耗尽（T35/T61/T67 同源形态可读到终局归因）。"""
    trace = [
        {"event": "verify", "session": "T61", "attempt": 1, "status": "retry",
         "checks": ["too_many_refs:8"]},
        {"event": "verify", "session": "T61", "attempt": 4, "status": "retry",
         "checks": ["too_many_refs:9"]},
        {"event": "gate_triggered", "session": "T61", "gate": "retry_exhausted",
         "reason": "验收重试耗尽"},
    ]
    events = collect_ref_budget_events(trace)
    kinds = [e.kind for e in events]
    assert kinds == ["conflict", "conflict", "final"]
    assert events[-1].payload["form"] == "retry_exhausted"


def test_empty_trace_returns_empty():
    assert collect_ref_budget_events([]) == []


def test_legacy_trace_without_budget_events():
    """历史 trace（无 verify/repair/ref_trim 事件）→ 空序列，不报错。"""
    legacy = [
        {"event": "intent", "session": "T01", "question": "q"},
        {"event": "search", "session": "T01", "query": "定金"},
        {"event": "observation", "session": "T01", "kept": ["a"]},
    ]
    assert collect_ref_budget_events(legacy) == []


def test_non_conflict_verify_not_recorded():
    """无冲突历史（verify 全过）→ 不产生 conflict/retry 事件。"""
    trace = [
        {"event": "verify", "session": "T01", "attempt": 1, "status": "pass",
         "checks": ["refs:3"]},
    ]
    events = collect_ref_budget_events(trace)
    # 首轮即 pass（无冲突）：只产 final（converged），无 conflict
    assert [e.kind for e in events] == ["final"]


def test_ref_trim_event_recorded():
    trace = [
        {"event": "verify", "session": "T44", "attempt": 1, "status": "retry",
         "checks": ["too_many_refs:8"]},
        {"event": "ref_trim", "session": "T44", "turn": 1, "removed": 2,
         "before": 8, "after": 6},
    ]
    events = collect_ref_budget_events(trace)
    kinds = [e.kind for e in events]
    assert "trim" in kinds
    trim = next(e for e in events if e.kind == "trim")
    assert trim.turn == 1


def test_aggregation_is_readonly():
    """聚合为只读操作：输入事件流逐位不变。"""
    trace = _trace_conflict_to_converged()
    snapshot = copy.deepcopy(trace)
    collect_ref_budget_events(trace)
    assert trace == snapshot


def test_zero_cite_early_exit_final_form():
    trace = [
        {"event": "verify", "session": "SC14", "attempt": 3, "status": "retry",
         "checks": ["no_citation"]},
        {"event": "gate_triggered", "session": "SC14", "gate": "zero_cite_early_exit",
         "reason": "连续零引用 3 次"},
    ]
    events = collect_ref_budget_events(trace)
    # 零引用打回不产 conflict（那是引用预算冲突），终局形态可读
    assert [e.kind for e in events] == ["final"]
    assert events[-1].payload["form"] == "zero_cite_early_exit"


def test_event_to_dict_contract():
    e = RefBudgetEvent(case_id="T01", turn=2, kind="conflict", payload={"refs": "7"})
    d = e.to_dict()
    assert d == {"case_id": "T01", "turn": 2, "kind": "conflict", "payload": {"refs": "7"}}