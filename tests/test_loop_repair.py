# -*- coding: utf-8 -*-
'''错误驱动修复（repair）的守卫：映射表完备、按缺陷分流、只有缺证据才重新检索。

反事实：删掉 DISPATCH 任一登记、或把 needs_new_evidence 全设为 True，
本文件前两条测试立刻变红。
'''
from __future__ import annotations

from app.loop import discipline, repair


def test_dispatch_covers_every_defect():
    assert set(repair.DISPATCH) == set(discipline.DEFECTS)
    assert set(repair.DEFECT_LABELS) == set(discipline.DEFECTS)
    for defect in discipline.DEFECTS:
        assert repair.DISPATCH[defect].defect == defect
        assert repair.DISPATCH[defect].action in repair.ACTIONS


def test_only_evidence_defects_may_retrieve_again():
    again = {d for d in discipline.DEFECTS if repair.DISPATCH[d].needs_new_evidence}
    assert again == {
        discipline.DEFECT_MISSING_EVIDENCE,
        discipline.DEFECT_WRONG_APPLICABILITY,
    }
    assert repair.DISPATCH[discipline.DEFECT_MISSING_EVIDENCE].action == repair.ACTION_RETRIEVE_MORE
    assert (
        repair.DISPATCH[discipline.DEFECT_WRONG_APPLICABILITY].action
        == repair.ACTION_RETRIEVE_CONSTRAINED
    )


def test_required_mapping():
    assert repair.DISPATCH[discipline.DEFECT_MISSING_POINTS].action == repair.ACTION_SUPPLEMENT
    assert repair.DISPATCH[discipline.DEFECT_VAGUE_CONCLUSION].action == repair.ACTION_REGENERATE_CONCLUSION
    assert repair.DISPATCH[discipline.DEFECT_CITATION_MISMATCH].action == repair.ACTION_FIX_CITATION
    assert repair.DISPATCH[discipline.DEFECT_TOO_MANY_REFS].action == repair.ACTION_TRIM_REFS
    assert repair.DISPATCH[discipline.DEFECT_OUT_OF_SCOPE].action == repair.ACTION_REFUSE


def test_checks_to_defects():
    assert repair.classify_from_checks(['too_many_refs:7'], 10) == (discipline.DEFECT_TOO_MANY_REFS,)
    assert repair.classify_from_checks(['no_citation'], 0) == (discipline.DEFECT_MISSING_EVIDENCE,)
    assert repair.classify_from_checks(['no_citation'], 5) == (discipline.DEFECT_CITATION_MISMATCH,)
    assert repair.classify_from_checks(['dangling_stripped:2'], 5) == (
        discipline.DEFECT_CITATION_MISMATCH,
    )
    assert repair.classify_from_checks(['refs:7'], 5) == ()
    assert repair.classify_from_checks([], 0) == ()


def test_plan_feedback_tells_what_to_change():
    points = repair.RepairTracker(max_repairs=2).plan([discipline.DEFECT_MISSING_POINTS])
    assert points is not None
    assert points.needs_new_evidence is False
    assert '不需要检索' in points.feedback
    assert '不要整体拒答' in points.feedback
    evidence = repair.RepairTracker(max_repairs=2).plan([discipline.DEFECT_MISSING_EVIDENCE])
    assert evidence is not None
    assert evidence.needs_new_evidence is True
    assert '允许再执行一次检索' in evidence.feedback


def test_plan_mentions_missing_points_and_unknown_facts():
    frame = discipline.decompose('押金是否约定过退还，这算不算违约？')
    cov = discipline.question_coverage(frame, '押金可以退。')
    plan = repair.RepairTracker().plan([discipline.DEFECT_MISSING_POINTS], cov, frame)
    assert plan is not None
    assert '缺失的核心要点' in plan.feedback
    assert '视情况而定' in plan.feedback


def test_tracker_limits_and_detects_repeats():
    tracker = repair.RepairTracker(max_repairs=1)
    first = tracker.plan([discipline.DEFECT_MISSING_POINTS])
    assert first is not None
    assert first.repeated is False
    again = tracker.plan([discipline.DEFECT_MISSING_POINTS])
    assert again is not None
    assert again.repeated is True
    assert again.feedback == ''
    assert tracker.plan([discipline.DEFECT_VAGUE_CONCLUSION]) is None
    assert len(tracker.records) == 1


def test_tracker_records_round_evidence():
    tracker = repair.RepairTracker(max_repairs=2)
    tracker.plan([discipline.DEFECT_MISSING_EVIDENCE])
    d = tracker.records[0].to_dict()
    assert d['repair_round'] == 1
    assert d['needs_new_evidence'] is True
    assert 'retrieval_allowed' in d['input_change']
    assert d['outcome'] == 'pending'


def test_outcome_backfill():
    cases = (
        ((), 'resolved'),
        ((discipline.DEFECT_MISSING_POINTS,), 'unchanged'),
        ((discipline.DEFECT_VAGUE_CONCLUSION,), 'changed_but_unresolved'),
    )
    for defects, expect in cases:
        tracker = repair.RepairTracker(max_repairs=2)
        tracker.plan([discipline.DEFECT_MISSING_POINTS])
        assert tracker.note_outcome(defects) == expect
        assert tracker.records[0].outcome == expect
    assert repair.RepairTracker().note_outcome(()) == ''


def test_max_repairs_from_env(monkeypatch):
    monkeypatch.delenv(repair.MAX_REPAIRS_ENV, raising=False)
    assert repair.max_repairs_from_env() == repair.DEFAULT_MAX_REPAIRS
    assert repair.max_repairs_from_env({repair.MAX_REPAIRS_ENV: '0'}) == 0
    assert repair.max_repairs_from_env({repair.MAX_REPAIRS_ENV: '5'}) == 5
    assert repair.max_repairs_from_env({repair.MAX_REPAIRS_ENV: 'abc'}) == repair.DEFAULT_MAX_REPAIRS
