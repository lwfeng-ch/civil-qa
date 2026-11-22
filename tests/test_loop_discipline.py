# -*- coding: utf-8 -*-
'''生成纪律（P0-4/P0-5）的反事实守卫。

两条纪律：
1. 默认关：CIVIL_QA_GEN_DISCIPLINE 未设真值时本模块不产生任何行为，引擎路径逐位不变；
2. 覆盖口径只有一套：阈值与 app/judge.KEY_POINT_THRESHOLD 同值同源，
   不允许在 app/loop 里另立第二套「覆盖」定义。

反事实：若有人把 switch_on() 改成恒 True，第一条测试立刻变红；
若把阈值改成为某道题凑出来的数，第二条测试立刻变红。
'''
from __future__ import annotations

from app import judge
from app.loop import discipline


def test_switch_defaults_off():
    assert discipline.switch_on({}) is False
    for raw in ('', '0', 'false', 'no', 'off', '2'):
        assert discipline.switch_on({discipline.SWITCH_ENV: raw}) is False, raw
    for raw in ('1', 'true', 'yes', 'on', 'TRUE', ' On '):
        assert discipline.switch_on({discipline.SWITCH_ENV: raw}) is True, raw


def test_coverage_threshold_has_one_source():
    assert discipline.COVERAGE_THRESHOLD == judge.KEY_POINT_THRESHOLD


def test_decompose_detects_definitive_question():
    frame = discipline.decompose('商家说最终解释权归他们，这算不算格式条款？')
    assert frame.answer_type == discipline.ANSWER_TYPE_DEFINITIVE
    assert '这算不算格式条款' in frame.required_points
    assert frame.to_dict()['required_points'] == list(frame.required_points)


def test_decompose_answer_types():
    assert discipline.decompose('定金和订金有什么区别？').answer_type == discipline.ANSWER_TYPE_COMPARISON
    assert discipline.decompose('楼上装修噪音扰民怎么办？').answer_type == discipline.ANSWER_TYPE_PROCEDURE
    assert discipline.decompose('介绍一下居住权').answer_type == discipline.ANSWER_TYPE_GENERAL


def test_decompose_extracts_facts_and_unknowns():
    frame = discipline.decompose('办了年卡，商家短信通知只能刷脸，押金是否约定过退还？')
    assert '短信' in frame.facts
    assert frame.unknown_facts
    assert set(frame.to_dict()) == {'answer_type', 'required_points', 'facts', 'unknown_facts'}


def test_decisive_objects_cut_the_asked_qualification():
    frame = discipline.decompose('商家说最终解释权归他们，这算不算格式条款？')
    assert '格式条款' in discipline.decisive_objects(frame)
    assert discipline.decisive_objects(discipline.decompose('楼上装修噪音扰民怎么办？')) == ()


def test_question_coverage_statuses():
    frame = discipline.QuestionFrame(required_points=('定金双倍返还',))
    covered = discipline.question_coverage(frame, '收受定金一方不履行债务，应当双倍返还定金。')
    assert covered.status == discipline.STATUS_COVERED
    assert covered.covered_ratio == 1.0
    uncovered = discipline.question_coverage(frame, '这个问题与押金无关。')
    assert uncovered.status == discipline.STATUS_UNCOVERED
    assert uncovered.covered_ratio == 0.0
    assert uncovered.missing == ('定金双倍返还',)


def test_question_coverage_partial_includes_decisive_point():
    frame = discipline.decompose('商家单方变更服务方式，这算不算格式条款？')
    rep = discipline.question_coverage(frame, '商家单方变更服务方式需要协商一致。')
    assert rep.status == discipline.STATUS_PARTIAL
    assert 'decisive' in {p.kind for p in rep.points}


def test_conclusion_vague_only_with_evidence():
    ans = '能不能要求返还取决于小区是否约定了收益归属。'
    assert discipline.conclusion_is_vague(ans, has_evidence=False) is False
    assert discipline.conclusion_is_vague(ans, has_evidence=True) is True
    assert discipline.conclusion_is_vague('能。扣除合理成本后的收益属于业主共有。', has_evidence=True) is False


def test_conclusion_vague_only_looks_at_the_head():
    ans = '能要求返还。' + '说明' * 300 + '例外：另有约定时取决于约定。'
    assert discipline.conclusion_is_vague(ans, has_evidence=True) is False


def test_structure_defects():
    frame = discipline.decompose('这算不算格式条款？')
    missing = discipline.detect_structure_defects(frame, '与本题无关的内容。', has_evidence=True)
    assert discipline.DEFECT_MISSING_POINTS in missing
    vague = discipline.detect_structure_defects(frame, '能不能主张要看你们怎么约定。', has_evidence=True)
    assert discipline.DEFECT_VAGUE_CONCLUSION in vague
    quiet = discipline.detect_structure_defects(frame, '要看你们怎么约定。', has_evidence=False)
    assert discipline.DEFECT_VAGUE_CONCLUSION not in quiet


def test_structure_defects_ignore_system_templates():
    """拒答/降级/范围守卫模板不是「待修复的答案」，不得产出结构缺陷。

    钉住 A5 臂实测的退化形态：对降级文案判「缺要点」，随后补答指令让模型提交
    逐字相同的答案，被 `repeated_answer` 收口（passed 11 -> 4）。
    """
    frame = discipline.decompose('商家说最终解释权归他们，这算不算格式条款？')
    degraded = '抱歉，本次回答未能完成。系统在第 2 轮触发资源门控【protocol_failure】。'
    assert discipline.is_system_template(degraded) is True
    assert discipline.detect_structure_defects(frame, degraded, has_evidence=True) == ()
    blocked = '本系统面向民事法律咨询，刑事案件不适合由本系统给出判断。'
    assert discipline.detect_structure_defects(frame, blocked, has_evidence=False) == ()
    # 空答案不归本函数管：verify 的 `empty_answer` check 已覆盖该形态，
    # 这里不重复判定，避免出现第二套口径。
    assert 'empty_answer' not in discipline.detect_structure_defects(
        frame, '', has_evidence=True
    )


def test_long_clause_required_points_do_not_raise_blocking_defect():
    """`required_points` 是整段子句，字面重合天然低，不得单独构成阻断缺陷。"""
    q = '婚后一方擅自把共同房产抵押给银行，另一方主张抵押无效并要求分割财产，能否得到支持？'
    frame = discipline.decompose(q)
    assert frame.required_points, '本用例依赖 decompose 切出子句'
    answer = '不能成立。依据《民法典》第1062条，婚后所得房产属于夫妻共同财产。'
    cov = discipline.question_coverage(frame, answer)
    # 覆盖报告本身仍如实反映「子句未覆盖」，只是不再据此触发修复
    assert cov.status in {discipline.STATUS_UNCOVERED, discipline.STATUS_PARTIAL}
    defects = discipline.detect_structure_defects(frame, answer, has_evidence=True, coverage=cov)
    assert discipline.DEFECT_MISSING_POINTS not in defects


def test_decisive_point_missing_still_blocks():
    """收紧触发条件后，真正被问的定性对象缺失仍然必须报缺陷。"""
    frame = discipline.decompose('商家说最终解释权归他们，这算不算格式条款？')
    assert discipline.detect_structure_defects(
        frame, '商家应当遵守诚实信用原则。', has_evidence=True
    )
    assert discipline.DEFECT_MISSING_POINTS in discipline.detect_structure_defects(
        frame, '商家应当遵守诚实信用原则。', has_evidence=True
    )


def test_missing_sections_is_a_soft_signal():
    assert set(discipline.missing_sections('')) == {'legal_basis', 'exception', 'consequence'}
    assert discipline.missing_sections('依据《民法典》第577条，违约方应当承担赔偿责任，除非另有约定。') == ()


def test_defect_vocabulary_is_stable():
    assert len(set(discipline.DEFECTS)) == 7
    assert set(discipline.DEFECTS) == {
        discipline.DEFECT_MISSING_EVIDENCE,
        discipline.DEFECT_WRONG_APPLICABILITY,
        discipline.DEFECT_MISSING_POINTS,
        discipline.DEFECT_VAGUE_CONCLUSION,
        discipline.DEFECT_CITATION_MISMATCH,
        discipline.DEFECT_TOO_MANY_REFS,
        discipline.DEFECT_OUT_OF_SCOPE,
    }
