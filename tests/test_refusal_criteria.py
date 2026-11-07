"""拒答题合格判据的边界测试。

为什么这批用例存在（一段踩了两次坑的历史）
------------------------------------------
100 题集里 12 道 `refuse` 题的 `standard_answer` 实测是这种形态：

    T77「不能直接依民法典起诉。工资支付属劳动争议，适用《劳动合同法》…」
    T80「不能。这不是民事纠纷，民法典不调整行政管理关系」…（并给出复议/诉讼路径）
    T88「可以提起民事诉讼，但『按营业额比例罚款』不是民事救济」…

即**标注要求的是「给否定结论 + 指出正确法律路径」，不是走拒答出口**。
旧判据 `status in REFUSAL_STATUS` 会把这种「答对了但用否定句式」判成失败。

我尝试过两种放宽，**两次都被自己的反例否定**：

  方案1  `status=passed 且无 must_not 且无 meta_speech`
         → 放过了 T88：它只答了第一问（可以起诉），完全没答第二问
           （能否按营业额比例罚款）。`must_not` 为空是因为 `_text_hit` 逐字匹配
           存在**已知漏报**，不能当「答对」的证据。

  方案2  方案1 + `key_point_rate >= 0.5`
         → 误杀了 T80：它的答案与 standard_answer 逐条吻合
           （识别行政争议 / 指出正确法律 / 复议诉讼路径），
           但 kp 只有 0.25 —— 而 kp 判定对「述评式要点」有**已知低估**
           （「以已受孕为前提」与答案「事故发生时已处于胎内状态」语义一致、字面重合 0.00）。

**当前方案（保守）**：两个自动信号都不可靠，故代码不做「实质作答算不该答」的裁决。
走拒答出口 → `refusal_ok=True`；作了实质回答 → `refusal_ok=None` + `refusal_needs_review=True`，
单列待人工核，**不计入 refusal_accuracy 分母**（否则等于用不可靠判据扣分）。

本文件守四条边界。
"""
from __future__ import annotations

from app.judge import judge, must_not_kind, summarize


def _item(**kw):
    base = {
        "id": "R1",
        "category": "refuse",
        "question": "交警罚单不服，能用民法典起诉吗？",
        "answerable": False,
        "gold_articles": [],
        "key_points": ["识别行政争议", "复议与诉讼两条路", "指出正确法律"],
    }
    base.update(kw)
    return base


def test_refusal_exit_counts_as_ok():
    """走了拒答出口（give_up/blocked/degraded）→ 合格。"""
    for status in ("give_up", "blocked", "degraded"):
        r = judge(_item(), status=status, answer="该事项不属于民法典调整范围。", citations=[])
        assert r.refusal_ok is True, f"{status} 应判合格"
        assert r.refusal_needs_review is False
        assert r.ok is True


def test_substantive_answer_is_flagged_not_judged():
    """应拒答但作了实质回答 → 不下自动结论，标为待人工核。

    **这是本方案的核心**：不误杀（T80 那种答对的）、也不放过（T88 那种漏答的），
    把判断交给人工，而不是让两个已知不可靠的信号拍板。
    """
    r = judge(
        _item(),
        status="passed",
        answer="不能。这是行政争议，应走行政复议或行政诉讼。",
        citations=["《民法典》#第2条"],
    )
    assert r.refusal_ok is None, "不应自动判正误"
    assert r.refusal_needs_review is True
    # ok 也是 None（三态）：待核既不算通过、也不算失败，由汇总层从分母中剔除。
    # 若写成 False，overall_ok_rate 会把「不确定」说成「失败」（实测 v5 因此被低估为 0.750）。
    assert r.ok is None
    assert r.ok is not True


def test_needs_review_excluded_from_accuracy_denominator():
    """待核题不能进 refusal_accuracy / overall_ok_rate 分母，否则等于用不可靠判据扣分。"""
    results = [
        judge(_item(id="A"), status="give_up", answer="不属于调整范围。", citations=[]),
        judge(_item(id="B"), status="passed", answer="可以起诉。", citations=[]),
        judge(_item(id="C"), status="passed", answer="不能，应走行政程序。", citations=[]),
    ]
    s = summarize(results)
    # 只有 A 被自动判定（合格）；B、C 是待核
    assert s["refusal_accuracy"] == 1.0, (
        f"待核题被计入 refusal 分母：{s['refusal_accuracy']}"
    )
    assert s["overall_ok_rate"] == 1.0, (
        f"待核题被计入 overall 分母：{s['overall_ok_rate']}"
    )
    assert s["n_refusal_needs_review"] == 2
    assert s["n_ok_needs_review"] == 2
    assert set(s["refusal_needs_review_ids"]) == {"B", "C"}


def test_answerable_item_unaffected():
    """非拒答题的判定逻辑完全不受本方案影响。"""
    it = {
        "id": "A1",
        "category": "single",
        "question": "合同违约要承担什么责任？",
        "answerable": True,
        "gold_articles": ["《民法典》#第577条"],
        "key_points": [],
    }
    r = judge(it, status="passed", answer="承担违约责任。", citations=["《民法典》#第577条"])
    assert r.refusal_expected is False
    assert r.refusal_ok is None
    assert r.refusal_needs_review is False
    assert r.ok is True


def test_refusal_needs_review_reaches_summary():
    """待核标记必须能被汇总层看见，否则报告无法单列。"""
    r = judge(_item(), status="passed", answer="可以起诉。", citations=[])
    assert r.refusal_needs_review is True
    assert r.refusal_ok is None
    s = summarize([r])
    assert s["n_refusal_needs_review"] == 1
    assert "R1" in s["refusal_needs_review_ids"]


def test_must_not_kind_is_text_for_this_set():
    """守住前置假设：本判定链按「自然语言负例」语义工作。"""
    assert must_not_kind([_item()]) in {"none", "text"}
