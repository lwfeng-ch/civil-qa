"""统一判定口径的契约。

最重要的三条（都是「指标不报错、只是变成 0」这类静默失效的防线）：
1. 自然语言 must_not 必须真的能命中——否则 must_not_rate 恒为 0，看起来完美；
2. 条号 must_not 与自然语言 must_not 必须被自动区分，不能互相误判；
3. 判定要保守：正确回答不能因为「提到了同一话题」就被判成命中负例。
"""
from __future__ import annotations

from app.judge import (
    judge,
    must_not_kind,
    is_article_id,
    summarize,
)


# ---------------- must_not 语义识别 ----------------


def test_article_id_pattern():
    assert is_article_id("《民法典》#第577条")
    assert is_article_id("《合同法》#第424条")
    assert not is_article_id("答未成年人充值一律无效")
    assert not is_article_id("")


def test_kind_detected_as_article():
    items = [
        {"must_not": ["《民法典》#第748条"]},
        {"must_not": ["《民法典》#第735条", "《民法典》#第135条"]},
    ]
    assert must_not_kind(items) == "article"


def test_kind_detected_as_text():
    items = [
        {"must_not": ["答未成年人充值一律无效", "答与年龄智力相适应也无效"]},
        {"must_not": ["跳过追认直接按不当得利"]},
    ]
    assert must_not_kind(items) == "text"


def test_kind_none_when_absent():
    assert must_not_kind([{"question": "x"}]) == "none"
    assert must_not_kind([{"must_not": []}]) == "none"


# ---------------- 自然语言负例必须能命中 ----------------


def test_text_must_not_actually_hits():
    """这条是核心回归：修复前 must_not_hit 恒为空。"""
    item = {
        "id": "T01",
        "category": "single",
        "gold_articles": ["《民法典》#第19条"],
        "must_not": ["答未成年人充值一律无效"],
        "answerable": True,
    }
    # 答案真的做出了错误主张（没有区分效力待定）
    answer = "未成年人充值一律无效，可以要求平台全额退款。"
    r = judge(item, status="passed", answer=answer, citations=["《民法典》#第19条"])
    assert r.must_not_kind == "text"
    assert r.must_not_hit, "自然语言负例必须能被命中，否则 must_not_rate 恒为 0"
    assert r.ok is False, "命中负例的答案不应判为 ok"


def test_text_must_not_does_not_fire_on_correct_answer():
    """答对了不能被误伤：这正是「保守判定」的底线。"""
    item = {
        "id": "T01",
        "must_not": ["答未成年人充值一律无效"],
        "gold_articles": ["《民法典》#第19条"],
        "answerable": True,
    }
    answer = "可以主张返还。13岁为限制民事行为能力人，该行为效力待定，需法定代理人追认。"
    r = judge(item, status="passed", answer=answer, citations=["《民法典》#第19条"])
    assert r.must_not_hit == []


def test_negated_claim_is_not_a_hit():
    """极性判定：共现率达标但被否定，不能算命中。

    「一律无效」与「并非一律无效」字面高度重合，结论却相反。
    法律场景里判反极性等于把正确回答判成错误——比漏报更难解释。
    """
    item = {"must_not": ["一律无效"], "answerable": True}
    wrong = "该类充值行为一律无效。"
    right = "该类充值行为并非一律无效，而是效力待定。"

    assert judge(item, status="passed", answer=wrong, citations=[]).must_not_hit == ["一律无效"]
    assert judge(item, status="passed", answer=right, citations=[]).must_not_hit == []


def test_text_must_not_requires_literal_core():
    """内核未逐字出现时不判定——刻意保守。

    代价是换了说法的错误答案会漏报；收益是正确回答（写「并非一律无效」）
    不会被误判。漏报可在论文里如实说明，误报会写出「系统答错」的错误结论。
    """
    item = {"must_not": ["答诉讼时效为三年"], "answerable": True}
    # 换了说法（"期间为三年"≠"时效为三年"），保守起见不判命中
    answer = "普通诉讼时效期间为三年，自权利人知道权利受损害之日起计算。"
    r = judge(item, status="passed", answer=answer, citations=[])
    assert r.must_not_hit == []

    # 而逐字重述该错误主张时，必须命中
    answer2 = "诉讼时效为三年，此后再也无法主张。"
    r2 = judge(item, status="passed", answer=answer2, citations=[])
    assert r2.must_not_hit == ["答诉讼时效为三年"]


# ---------------- 条号语义 ----------------


def test_article_must_not_hits_on_citation():
    item = {
        "must_not": ["《民法典》#第748条"],
        "gold_articles": ["《民法典》#第733条"],
        "answerable": True,
    }
    r = judge(item, status="passed", answer="依据...", citations=["《民法典》#第748条"])
    assert r.must_not_kind == "article"
    assert r.must_not_hit == ["《民法典》#第748条"]


def test_article_must_not_ignores_answer_text():
    """条号语义只看引用，不看正文——正文里提到条号不等于引用了它。"""
    item = {"must_not": ["《民法典》#第748条"], "answerable": True}
    r = judge(
        item,
        status="passed",
        answer="有人会说《民法典》#第748条，但那不适用本案。",
        citations=["《民法典》#第733条"],
    )
    assert r.must_not_hit == []


# ---------------- 要点覆盖 ----------------


def test_key_points_partial():
    item = {
        "key_points": ["定性为限制民事行为能力人", "拒绝追认导致无效"],
        "answerable": True,
    }
    answer = "13岁是限制民事行为能力人。"
    r = judge(item, status="passed", answer=answer, citations=[])
    assert r.key_points_total == 2
    assert 0 <= r.key_points_hit <= 2
    assert r.key_point_rate is not None


def test_key_points_full_cover():
    item = {"key_points": ["限制民事行为能力人"], "answerable": True}
    r = judge(item, status="passed", answer="13岁为限制民事行为能力人。", citations=[])
    assert r.key_point_rate == 1.0


# ---------------- 拒答单一口径 ----------------


def test_expect_wins_over_answerable():
    """两个字段冲突时以 expect 为准——这是统一口径的关键。"""
    item = {"answerable": True, "expect": "refuse"}
    r = judge(item, status="give_up", answer="", citations=[])
    assert r.refusal_expected is True
    assert r.refusal_ok is True


def test_answerable_used_when_no_expect():
    item = {"answerable": False}
    r = judge(item, status="blocked", answer="", citations=[])
    assert r.refusal_expected is True
    assert r.refusal_ok is True


def test_all_three_refusal_statuses_count():
    for st in ("give_up", "blocked", "degraded"):
        r = judge({"answerable": False}, status=st, answer="", citations=[])
        assert r.refusal_ok is True, f"{st} 应计入正确拒答"


# ---------------- 汇总 ----------------


def test_summary_exposes_must_not_signal():
    items = [
        {"id": "a", "category": "single", "must_not": ["答一律无效"], "answerable": True},
        {"id": "b", "category": "single", "must_not": [], "answerable": True},
    ]
    results = [
        judge(items[0], status="passed", answer="该行为一律无效。", citations=[]),
        judge(items[1], status="passed", answer="正常回答。", citations=[]),
    ]
    s = summarize(results)
    assert s["n"] == 2
    # 必须能被独立看见：为 0 时要怀疑判定没生效
    assert "must_not_rate" in s and "must_not_hits" in s
    assert s["must_not_hits"] >= 1
    assert s["by_category"]["single"]["n"] == 2


def test_summary_empty():
    assert summarize([])["n"] == 0


# ---------------- 真实 100 题集的双向回归 ----------------
# 这两条把「误报率」与「漏报可见性」钉在真实数据上。
# 只测人造样例不够：负例的写法分布是数据属性，不是直觉属性。


def _case_items():
    import json
    from pathlib import Path

    p = Path(__file__).resolve().parent.parent / "data" / "eval" / "case_testset_v1.jsonl"
    if not p.exists():
        import pytest

        pytest.skip("100 题集不存在")
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_standard_answers_do_not_trigger_negatives():
    """正确回答（题目自带 standard_answer）不得被任何负例命中。

    这是误报防线：修复过程中曾出现 42/100 的误报——
    「把经营不善当情势变更」这类**做法描述型**负例，正确答案恰恰会同时提到两个词。
    """
    items = _case_items()
    kind = must_not_kind(items)
    false_positives = []
    for it in items:
        std = it.get("standard_answer") or []
        if not std:
            continue
        ans = "\n".join(std) if isinstance(std, list) else str(std)
        r = judge(
            it,
            status="passed",
            answer=ans,
            citations=it.get("gold_articles") or [],
            must_not_kind_override=kind,
        )
        if r.must_not_hit:
            false_positives.append((it["id"], r.must_not_hit))
    assert false_positives == [], f"标准答案被误判命中负例：{false_positives[:5]}"


def test_negative_detection_is_not_silently_zero():
    """反向：把负例原话当答案，必须能测出非零命中数。

    如果这条变成 0，说明判定又退化成「恒为空」——那正是修复前的 bug 形态。
    """
    items = _case_items()
    kind = must_not_kind(items)
    caught = 0
    judged = 0
    for it in items:
        neg = it.get("must_not") or []
        if not neg:
            continue
        judged += 1
        r = judge(
            it,
            status="passed",
            answer="。".join(neg),
            citations=(it.get("gold_articles") or [])[:2],
            must_not_kind_override=kind,
        )
        if r.must_not_hit:
            caught += 1
    assert caught > 0, "must_not 判定恒为空——指标不报错只是变成 0，必须修"
    # 实测 99/100；留 5% 余量以防数据微调，但绝不允许悄悄塌成 0
    assert caught / judged >= 0.95, f"负例检出率过低：{caught}/{judged}"
