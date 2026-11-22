"""P0-1 派生语义层与 R-02 口径修复的契约。

为什么这批用例存在
------------------
`status` 与 `ok` 是两套独立判据：`status != "passed"` **不等于**「答案错」。
审计报告 `reports/评测口径审计-2026-11-15.md` 从原始 json 复算得到的证据是：

  - jsonmode 跑次有 5 道 `status != passed` 但 `ok=True` 的题
    （give_up 1 + degraded 3 + blocked 1）——它们是**正确拒答**，不是失败题；
  - 同时有 1 道 `status = passed` 却命中负例的题（T04）——**流程走完不等于答对**。

把前者算成「答错」会把拒答能力写成 0 分；把后者算成「答对」会把流程完成率
当成准确率。两者都是论文级错误结论，所以派生层必须把它们拆开。

本文件守七件事：
1. 正确拒答不被计为错误答案；
2. 执行失败（传输/协议/门控）与法律答案错误分开统计；
3. 部分回答独立可统计，不并入任何一侧；
4. `ok is None` 剔除后分母正确，且 `n_excluded` 与之一致（R-02）；
5. 未知项落 `unknown` / 待人工核，不强制归类；
6. 旧格式逐题记录可复算，且旧字段一个不丢、不被改写；
7. 每个指标声明的分母与实际分母一致。
"""
from __future__ import annotations

import json

from app.judge import (
    ANSWER_STATUS_VALUES,
    CITATION_CORRECTNESS_VALUES,
    DERIVED_FIELDS,
    failure_kind,
    judge,
    rederive_row,
    summarize,
)


def _answer_item(**kw) -> dict:
    base = {
        "id": "A1",
        "category": "single",
        "question": "合同违约要承担什么责任？",
        "answerable": True,
        "gold_articles": ["《民法典》#第577条"],
        "key_points": [],
    }
    base.update(kw)
    return base


def _refuse_item(**kw) -> dict:
    base = {
        "id": "R1",
        "category": "refuse",
        "question": "交警罚单不服，能用民法典起诉吗？",
        "answerable": False,
        "gold_articles": [],
        "key_points": [],
    }
    base.update(kw)
    return base


# ---------------------------------------------- ① 正确拒答 ≠ 错误答案


def test_correct_refusal_is_not_an_error_answer():
    """走了拒答出口 → 判合格，且**不进** correctness 分母。"""
    r = judge(_refuse_item(), status="give_up", answer="该事项不属于民法典调整范围。", citations=[])
    assert r.refusal_ok is True
    assert r.answer_status == "answered_ok"
    assert r.refusal_correctness is True
    # 拒答题不能进 correctness 分母，否则「拒答对了」会被算成「答对了」，正确率虚高
    assert r.correctness is None
    assert r.execution_failure is False

    s = summarize([r])
    assert s["n_legal_answer_error"] == 0
    assert s["legal_answer_error_ids"] == []
    assert s["n_correctness_denominator"] == 0
    assert s["refusal_accuracy"] == 1.0


def test_blocked_refusal_also_counts_as_ok_not_error():
    """`blocked`（超范围拦截）同样是合法拒答，不能被写成「没答对」。"""
    r = judge(_refuse_item(), status="blocked", answer="", citations=[], checks=["scope:刑事法律问题"])
    assert r.answer_status == "answered_ok"
    assert r.correctness is None
    # scope 拦截属 info 档：是「按规则挡下」，不是执行缺陷
    assert r.execution_failure is False
    assert failure_kind("scope:刑事法律问题") == "info"


# ------------------------------------ ② 执行失败 vs 法律答案错误


def test_execution_failure_is_separated_from_legal_answer_error():
    infra = judge(
        _answer_item(id="X1"),
        status="degraded",
        answer="",
        citations=[],
        checks=["gate:transport_failure"],
    )
    legal = judge(
        {
            "id": "X2",
            "category": "single",
            "answerable": True,
            "gold_articles": ["《民法典》#第19条"],
            "must_not": ["答未成年人充值一律无效"],
        },
        status="passed",
        answer="未成年人充值一律无效，可以要求平台全额退款。",
        citations=["《民法典》#第19条"],
        checks=["refs:4"],
    )

    assert infra.execution_failure is True
    assert infra.failure_types == ["gate:transport_failure"]
    assert infra.answer_status == "no_substantive_answer"
    assert infra.correctness is None

    assert legal.execution_failure is False
    assert legal.correctness is False

    s = summarize([infra, legal])
    assert s["n_execution_failure"] == 1 and s["execution_failure_ids"] == ["X1"]
    assert s["n_legal_answer_error"] == 1 and s["legal_answer_error_ids"] == ["X2"]
    assert s["n_infra_failure"] == 1
    assert s["failure_kind_counts"]["infra"] == 1
    # 两个数分开：执行失败不折算成答错，答错也不折算成执行失败
    assert s["n_execution_failure"] + s["n_legal_answer_error"] == 2


def test_runner_error_prefix_is_infra_not_gate():
    """历史 json 的 checks 形如 `runner_error: TimeoutError`，必须归到 infra 档。"""
    r = judge(
        _answer_item(id="E1"),
        status="error",
        answer="",
        citations=[],
        checks=["runner_error: TimeoutError"],
    )
    assert [failure_kind(t) for t in r.failure_types] == ["infra"]
    assert r.execution_failure is True
    assert r.execution_status == "error"


# ------------------------------------------------ ③ 部分回答独立统计


def test_partial_answer_is_counted_separately():
    r = judge(
        _answer_item(id="P1"),
        status="give_up",
        answer="先说明一点，责任要视情形而定。",
        citations=[],
        checks=["retry_exhausted"],
    )
    assert r.partial_answer is True
    assert r.substantive_answer is False
    assert r.correctness is None
    assert r.answer_status == "no_substantive_answer"

    s = summarize([r])
    assert s["n_partial_answer"] == 1 and s["partial_answer_ids"] == ["P1"]
    assert s["n_legal_answer_error"] == 0
    assert s["n_correctness_denominator"] == 0


# --------------------------------------------- ④ R-02 分母口径修复


def test_r02_category_ok_rate_uses_same_denominator_as_overall():
    """R-02：旧 `by_category.ok_rate` 未剔除 `ok is None`，把 refuse 类压到 0.4167。

    审计报告复算：refuse 类 12 题里 7 题 ok=None，按全局同口径应为 5/5 = 1.0。
    """
    judged = judge(_refuse_item(id="R1"), status="give_up", answer="不属于调整范围。", citations=[])
    review = judge(_refuse_item(id="R2"), status="passed", answer="可以起诉。", citations=[])
    assert review.ok is None

    s = summarize([judged, review])
    cat = s["by_category"]["refuse"]
    assert cat["n"] == 2
    assert cat["n_excluded"] == 1
    assert cat["ok_rate_denominator"] == 1
    assert cat["ok_rate"] == 1.0              # R-02 之前这里是 0.5
    assert cat["ok_rate_incl_review"] == 0.5  # 旧口径仍可读出
    # 与全局同口径
    assert cat["ok_rate"] == s["overall_ok_rate"]
    assert s["n_ok_rate_denominator"] == 1
    assert s["n_ok_excluded"] == 1


def test_semantics_change_is_declared_in_summary():
    r = judge(_answer_item(), status="passed", answer="承担违约责任。", citations=["《民法典》#第577条"])
    s = summarize([r])
    changed = {c["metric"] for c in s["metric_semantics_changed"]}
    assert "by_category[*].ok_rate" in changed


# ------------------------------------- ⑤ 未知项不强制归类


def test_unknown_facts_stay_unknown():
    r = judge(_refuse_item(), status="passed", answer="可以起诉。", citations=[])
    assert r.answer_status == "refusal_needs_review"
    assert r.review_required is True
    assert r.applicability_correctness == "unknown"
    assert r.citation_correctness == "not_applicable"  # gold 为空，不得臆造 full/none
    assert r.answer_status in ANSWER_STATUS_VALUES
    assert r.citation_correctness in CITATION_CORRECTNESS_VALUES

    s = summarize([r])
    assert s["n_unknown_applicability"] == 1
    assert "unknown" in s["applicability_correctness_note"]
    assert s["n_review_required"] == 1 and s["review_required_ids"] == ["R1"]
    # 待核题既不进 overall 分母，也不进 correctness 分母
    assert s["n_ok_rate_denominator"] == 0
    assert s["n_correctness_denominator"] == 0


def test_citation_correctness_domain():
    full = judge(_answer_item(), status="passed", answer="承担违约责任。", citations=["《民法典》#第577条"])
    part = judge(
        _answer_item(gold_articles=["《民法典》#第577条", "《民法典》#第584条"]),
        status="passed",
        answer="承担违约责任。",
        citations=["《民法典》#第577条"],
    )
    none = judge(_answer_item(), status="passed", answer="承担违约责任。", citations=["《民法典》#第1条"])
    assert full.citation_correctness == "full"
    assert part.citation_correctness == "partial"
    assert none.citation_correctness == "none"


# ------------------------------- ⑥ 旧格式记录可复算、旧字段不丢

LEGACY_ROW = {
    "id": "T77",
    "category": "refuse",
    "status": "give_up",
    "answerable": False,
    "gold": [],
    "citations": [],
    "answer": "该事项不属于民法典调整范围。",
    "refusal_ok": True,
    "must_not_hit": [],
    "key_point_rate": None,
    "key_points_missing": [],
    "meta_speech": False,
    "ok": True,
    "precision": None,
    "recall": None,
    "rounds": 3,
    "tokens": 1234,
    "checks": [],
}


def test_legacy_row_is_rederivable_and_not_mutated():
    before = json.loads(json.dumps(LEGACY_ROW, ensure_ascii=False))
    derived = rederive_row(LEGACY_ROW)
    assert LEGACY_ROW == before, "复算不得改写历史逐题记录"
    assert set(derived) == set(DERIVED_FIELDS)
    assert derived["execution_status"] == "give_up"
    assert derived["answer_status"] == "answered_ok"
    assert derived["refusal_correctness"] is True
    assert derived["correctness"] is None
    assert derived["review_required"] is False


def test_minimal_legacy_row_does_not_crash():
    derived = rederive_row({"id": "Z"})
    assert derived["execution_status"] == "unknown"
    assert derived["applicability_correctness"] == "unknown"
    assert derived["answer_status"] in ANSWER_STATUS_VALUES
    assert derived["failure_types"] == []


def test_old_keys_survive_in_row_and_summary():
    r = judge(_answer_item(), status="passed", answer="承担违约责任。", citations=["《民法典》#第577条"])
    row = r.to_row()
    for k in (
        "id",
        "category",
        "status",
        "citation_precision",
        "citation_recall",
        "must_not_hit",
        "must_not_kind",
        "key_point_rate",
        "key_points_missing",
        "refusal_ok",
        "refusal_needs_review",
        "meta_speech",
        "over_cite",
        "ok",
    ):
        assert k in row, f"旧字段 {k} 不能消失"
    for k in DERIVED_FIELDS:
        assert k in row, f"派生字段 {k} 未落进逐题记录"

    s = summarize([r])
    for k in (
        "n",
        "completion_rate",
        "overall_ok_rate",
        "n_ok_needs_review",
        "ok_needs_review_ids",
        "citation_precision",
        "citation_recall",
        "key_point_rate",
        "must_not_hits",
        "must_not_rate",
        "refusal_accuracy",
        "n_refusal_needs_review",
        "by_category",
    ):
        assert k in s, f"旧汇总键 {k} 不能消失"


# ------------------------------- ⑦ 声明的分母 = 实际分母


def test_declared_denominators_match_actual_denominators():
    a = judge(_answer_item(id="A"), status="passed", answer="承担违约责任。", citations=["《民法典》#第577条"])
    b = judge(_answer_item(id="B"), status="degraded", answer="", citations=[], checks=["retry_exhausted"])
    c = judge(_refuse_item(id="C"), status="give_up", answer="", citations=[])
    d = judge(_refuse_item(id="D"), status="passed", answer="可以起诉。", citations=[])
    results = [a, b, c, d]
    s = summarize(results)

    assert s["n_ok_rate_denominator"] == len([r for r in results if r.ok is not None])
    assert s["n_ok_excluded"] == len([r for r in results if r.ok is None])
    assert s["n_ok_rate_denominator"] + s["n_ok_excluded"] == s["n"]

    refusable = [r for r in results if r.refusal_expected]
    assert s["refusal_accuracy_denominator"] == len([r for r in refusable if r.refusal_ok is not None])

    fact = [r for r in results if r.correctness is not None]
    assert s["n_correctness_denominator"] == len(fact)
    assert s["n_correctness_denominator"] + s["n_correctness_excluded"] == s["n"]
    assert s["correctness_rate"] == round(sum(1 for r in fact if r.correctness) / len(fact), 4)

    for cat, sub in s["by_category"].items():
        rows = [r for r in results if (r.category or "unknown") == cat]
        assert sub["n"] == len(rows)
        assert sub["ok_rate_denominator"] == len([r for r in rows if r.ok is not None])
        assert sub["ok_rate_denominator"] + sub["n_excluded"] == sub["n"]

    for metric in (
        "completion_rate",
        "overall_ok_rate",
        "refusal_accuracy",
        "correctness_rate",
        "execution_failure_rate",
    ):
        assert metric in s["metric_formulas"], f"{metric} 缺公式"
