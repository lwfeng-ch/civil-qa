# -*- coding: utf-8 -*-
"""数值影子校验器（M3b）回归守卫：三态判定、数据驱动规则表、误报控制。

为什么这些用例重要
------------------
1. **只诊断不门控**是红线：误报会让「系统答对了」被判错，比漏报更难解释；
   spec 要求误报率 <2% 才允许进门控评估。
2. **中文数字三重形态**（条文「百分之二十」vs 答案「20%」vs 口语「二成」）
   是字符串比对必然漏判的场景，normalize_number 是唯一数值入口。
3. 规则表数据驱动：新增规则只加记录不改代码（新增一条规则零代码 diff）。
"""
from __future__ import annotations

import pytest

from app.corpus.cn_number import normalize_number
from app.verify import numeric_shadow as ns
from app.verify.verdict import Citation


# ---------------------------------------------------------------- normalize_number

@pytest.mark.parametrize("text,want", [
    ("百分之二十", 0.2),
    ("百分之20", 0.2),
    ("20%", 0.2),
    ("20％", 0.2),  # 全角
    ("百分之三十", 0.3),
    ("二成", 0.2),
    ("三成五", 0.35),
    ("两倍", 2.0),
    ("双倍", 2.0),
    ("三倍", 3.0),
    ("二十", 20.0),
    ("20", 20.0),
    ("1.5", 1.5),
])
def test_normalize_number_forms(text, want):
    assert normalize_number(text) == want


@pytest.mark.parametrize("text", ["", "abc", "未知", "若干"])
def test_normalize_number_unparseable_returns_none(text):
    assert normalize_number(text) is None


# ---------------------------------------------------------------- 影子校验三态

def _deposit_cite(snippet="定金数额不得超过主合同标的额的百分之二十"):
    return Citation(
        article_id="《民法典》#第586条", law="民法典", article_no=586,
        article_no_cn="第五百八十六条", snippet=snippet, context="",
    )


def _by_rule_id(diags):
    return {d.rule_id: d for d in diags}


def test_shadow_diagnostic_when_exceeds_cap():
    """答案数值超上限 → diagnostic（不漏报）。"""
    diags = ns.shadow_check_numbers(
        "定金问题", "定金约定为主合同标的额的30%。", [_deposit_cite()]
    )
    d = _by_rule_id(diags)["deposit_cap_20pct"]
    assert d.status == "diagnostic"
    assert "0.3" in d.detail


def test_shadow_pass_when_same_value_different_form():
    """条文写「百分之二十」、答案写「20%」→ 判一致（不误报，中文数字归一核心价值）。"""
    diags = ns.shadow_check_numbers(
        "定金问题", "定金不得超过标的额的20%。", [_deposit_cite()]
    )
    d = _by_rule_id(diags)["deposit_cap_20pct"]
    assert d.status == "pass"


def test_shadow_pass_with_cn_form_in_answer():
    """答案用中文数字形态「百分之二十」→ 同样 pass。"""
    diags = ns.shadow_check_numbers(
        "定金问题", "定金不得超过标的额的百分之二十。", [_deposit_cite()]
    )
    assert _by_rule_id(diags)["deposit_cap_20pct"].status == "pass"


def test_shadow_not_applicable_when_terms_missing():
    """答案没谈定金 / 引用条文没谈定金 → not_applicable（零噪声）。"""
    # 答案未命中触发词
    diags = ns.shadow_check_numbers("违约金问题", "违约金按损失计算。", [_deposit_cite()])
    assert _by_rule_id(diags)["deposit_cap_20pct"].status == "not_applicable"
    # 引用条文未命中触发词（答案谈了但依据不在场）
    other = Citation(
        article_id="《民法典》#第1条", law="民法典", article_no=1,
        article_no_cn="第一条", snippet="立法目的条款", context="",
    )
    diags = ns.shadow_check_numbers("定金问题", "定金按标的额计算。", [other])
    assert _by_rule_id(diags)["deposit_cap_20pct"].status == "not_applicable"
    # 答案无任何数值
    diags = ns.shadow_check_numbers("定金问题", "定金数额依约定。", [_deposit_cite()])
    assert _by_rule_id(diags)["deposit_cap_20pct"].status == "not_applicable"


def test_shadow_check_items_format():
    """诊断项格式：numeric_shadow:<rule_id>:<status>（并入 checks 的形态）。"""
    diags = ns.shadow_check_numbers(
        "定金问题", "定金为主合同标的额的30%。", [_deposit_cite()]
    )
    checks = [d.to_check() for d in diags]
    assert "numeric_shadow:deposit_cap_20pct:diagnostic" in checks


def test_shadow_rules_data_driven():
    """新增规则只加记录不改代码：构造临时规则验证零代码扩展。"""
    custom = ns.NumericRule(
        rule_id="test_ratio_3x", article_id="《民法典》#第X条",
        kind="ratio", value=0.03, trigger_terms=("月息",),
    )
    diags = ns.shadow_check_numbers("月息问题", "月息3%。", [
        _deposit_cite(snippet="月息约定受LPR四倍上限约束")], rules=[custom],
    )
    assert _by_rule_id(diags)["test_ratio_3x"].status == "pass"


def test_shadow_deterministic():
    q, a, c = "定金问题", "定金为主合同标的额的30%。", [_deposit_cite()]
    r1 = ns.shadow_check_numbers(q, a, c)
    r2 = ns.shadow_check_numbers(q, a, c)
    assert [d.to_check() for d in r1] == [d.to_check() for d in r2]


def test_shadow_no_citations_all_not_applicable():
    diags = ns.shadow_check_numbers("定金问题", "定金为30%。", [])
    assert all(d.status == "not_applicable" for d in diags)


def test_default_rules_table_contract():
    """首批 3 条规则：id/article/kind/value/trigger 全字段齐备。"""
    assert len(ns.DEFAULT_RULES) >= 3
    for rule in ns.DEFAULT_RULES:
        assert rule.rule_id and rule.article_id
        assert rule.kind in ("cap", "floor", "ratio")
        assert rule.trigger_terms