# -*- coding: utf-8 -*-
"""反向指令的交替震荡必须有裁决层，否则 loop 会原地打转直到判死。

回归背景（2026-11-16，T46 三次串行探针 + 三次复测，v10 + 四开关 + JSON_MODE，
prompt_fingerprint=8eae43e2 / 4179 字符）：修好「沉默打回」后 verify 每轮都能给出
原因，但两条指令方向相反 ——
    attempt1 ['refs:7','too_many_refs:7'] → 删引用
    attempt2 ['refs:6','chain:repair']    → 补引用
    attempt3 ['refs:7','too_many_refs:7'] → 又删
    attempt4 ['refs:6','chain:repair']    → 又补
    final: give_up / retry_exhausted（21,732 token 换 84 字符模板）
`RepairTracker._seen` 只按签名计数，识别不到 A→B→A→B：A 要到第三次才被记成
「重复」，那时两轮 token 已烧掉；且「重复」计划只返回空反馈，等于没有裁决。

反事实：删掉 `plan()` 里对 `_arbitrate()` 的调用，本文件第一条立刻变红。
"""
from __future__ import annotations

from app.loop import discipline, repair

TRIM = discipline.DEFECT_TOO_MANY_REFS
FIX = discipline.DEFECT_CITATION_MISMATCH


def _tracker() -> repair.RepairTracker:
    return repair.RepairTracker(max_repairs=4)


def test_alternating_reverse_instructions_are_arbitrated():
    """删→补→删→补 的交替必须被合成一条可执行指令，而不是各发一条相反指令。"""
    t = _tracker()
    assert t.plan([TRIM]) is not None
    plan = t.plan([FIX])
    assert plan is not None, "反向指令的交替必须先被裁决"
    assert set(plan.defects) == {TRIM, FIX}
    assert repair.ACTION_TRIM_REFS in plan.actions
    assert repair.ACTION_FIX_CITATION in plan.actions
    assert plan.needs_new_evidence is False, "裁决不得要求重新检索：现有证据已足够"
    for word in ("冲突裁决", "挪", "结论句", "不得删减"):
        assert word in plan.feedback, f"裁决反馈缺少关键指令：{word}"


def test_arbitration_fires_at_most_once():
    """裁决只发一次：第二次仍交替说明改不动，交回引擎原有出口。"""
    t = _tracker()
    t.plan([TRIM])
    assert t.plan([FIX]) is not None
    again = t.plan([TRIM])
    assert again is not None
    assert not again.feedback, "第二次交替不得再发裁决，否则裁决层自己变成无限重试"


def test_same_signature_repeat_semantics_unchanged():
    """同一缺陷连续重复的既有语义不变：repeated=True 且不带反馈。"""
    t = _tracker()
    first = t.plan([discipline.DEFECT_MISSING_POINTS])
    assert first is not None and first.feedback
    again = t.plan([discipline.DEFECT_MISSING_POINTS])
    assert again is not None and again.repeated is True
    assert not again.feedback


def test_unrelated_alternation_is_not_arbitrated():
    """无关缺陷的交替不得误判为冲突。"""
    t = _tracker()
    t.plan([discipline.DEFECT_MISSING_POINTS])
    plan = t.plan([discipline.DEFECT_VAGUE_CONCLUSION])
    assert plan is not None
    assert "冲突裁决" not in plan.feedback


def test_both_defects_in_one_round_follow_normal_plan():
    """同一轮内同时出现两个缺陷属正常组合，不得触发裁决文案（那是跨轮才需要）。"""
    t = _tracker()
    plan = t.plan([TRIM, FIX])
    assert plan is not None
    assert set(plan.defects) == {TRIM, FIX}
    assert "冲突裁决" not in plan.feedback
