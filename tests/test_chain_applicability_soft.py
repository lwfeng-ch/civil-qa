# -*- coding: utf-8 -*-
"""适用性冲突是诊断信号，不得单独把答案打回；真错引仍必须打回。

实测依据（2026-11-16，T46 三次 A9 探针，v10 + 四开关 + JSON_MODE +
CIVIL_QA_CHAIN_INHERIT=1，prompt_fingerprint=8eae43e2 / 4179 字符）：
run1 的 checks 是 ['refs:4','chain:repair','chain:app:不适用']，此后每轮都挂着同一句
reason 直到 retry_exhausted。适用性冲突的输入是检索到的条文与题面事实的确定性比对，
模型既改不了条文集合也推翻不了判定，唯一「修法」是删掉那条引用 —— 而那会撞
no_citation 或让核心结论失去支撑。用模型无从修的信号否决作答，是端到端净损失。

反事实：把 run_chain 里 soft 分支恢复成 VERDICT_REPAIR，第一条立刻变红；
把 hard 也降级，第二/三条变红。

桩签名注意：`check_applicability(question, citations, retriever)` 是**三**形参，
`check_existence(citations, retriever)` 是两形参。上一版把前者也写成两形参，
5 条守卫全红（TypeError），那是守卫自身的 bug，不是实现错。
"""
from __future__ import annotations

from app.applicability.schema import ApplicabilityLevel, ApplicabilityResult
from app.verify import chain as ch

AID = "《民法典》#第1199条"
#: 单句自带引用 → 存在性 ok、核心论断 supported（不依赖继承开关，便于隔离变量）。
ANSWER = f'依据《民法典》第1199条规定，教育机构未尽管理职责应当承担侵权责任<ref id="{AID}"/>。'


def _ok_existence(citations, retriever):
    return [ch.ExistenceCheck(AID, "民法典", 1199, ch.EXIST_OK, True, True, ("原文",), "通过")]


def _conflict(question, citations, retriever):
    return [
        ApplicabilityResult(
            article_id=AID,
            applicability=ApplicabilityLevel.NOT_APPLICABLE,
            reason="硬冲突：条文限定「限制民事行为能力人」，题面年龄定档为「无民事行为能力人」，档位相斥",
        )
    ]


def _run(
    monkeypatch,
    *,
    existence=_ok_existence,
    applicability=_conflict,
    answer=ANSWER,
    stripped=(),
    before=None,
):
    monkeypatch.setattr(ch, "check_existence", existence)
    monkeypatch.setattr(ch, "check_applicability", applicability)
    return ch.run_chain(
        "8 岁孩子在学校被同学打伤，学校要负责吗？",
        answer,
        [object()],
        None,
        stripped=stripped,
        answer_before_strip=before,
        enabled=True,
    )


def test_applicability_conflict_alone_is_partial_not_repair(monkeypatch):
    """只有适用性冲突 → partial（放行作答），且诊断仍完整留痕。"""
    rep = _run(monkeypatch)
    assert rep.verdict == ch.VERDICT_PARTIAL, rep.feedback
    assert "chain:partial" in rep.checks
    assert any(c.startswith("chain:app:") for c in rep.checks), rep.checks


def test_applicability_conflict_plus_existence_error_still_repairs(monkeypatch):
    """适用性冲突 + 存在性硬错 → 仍必须打回：不得借降级放过真错引。"""

    def bad_existence(citations, retriever):
        return [
            ch.ExistenceCheck(
                AID, "民法典", 1199, ch.EXIST_NOT_IN_LAW, False, None, (), "法名与归属不符"
            )
        ]

    rep = _run(monkeypatch, existence=bad_existence)
    assert rep.verdict == ch.VERDICT_REPAIR
    assert "chain:repair" in rep.checks


def test_applicability_conflict_plus_unsupported_core_still_repairs(monkeypatch):
    """适用性冲突 + 核心结论无支撑 → 仍必须打回。"""
    rep = _run(monkeypatch, answer="因此，学校应当承担全部赔偿责任。")
    assert rep.verdict == ch.VERDICT_REPAIR
    assert "chain:repair" in rep.checks


def test_applicability_conflict_plus_masking_risk_still_repairs(monkeypatch):
    """适用性冲突 + 删引用掩盖结论 → 仍必须打回。"""
    answer = "依据《民法典》第1199条规定，教育机构未尽管理职责应当承担侵权责任。"
    rep = _run(monkeypatch, answer=answer, stripped=(AID,), before=answer)
    assert rep.masking_risk is True
    assert rep.verdict == ch.VERDICT_REPAIR


def test_no_conflict_keeps_ok(monkeypatch):
    """无冲突时仍是 ok：本次改动只降级冲突，不改变正常路径。"""

    def no_conflict(question, citations, retriever):
        return [
            ApplicabilityResult(
                article_id=AID,
                applicability=ApplicabilityLevel.DIRECT,
                reason="可判条件全部命中",
            )
        ]

    rep = _run(monkeypatch, applicability=no_conflict)
    assert rep.verdict == ch.VERDICT_OK, rep.feedback
    assert "chain:ok" in rep.checks
