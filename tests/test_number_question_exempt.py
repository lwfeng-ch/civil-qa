# -*- coding: utf-8 -*-
"""P-3 守卫：题面数字豁免的真值表 + 关闭态逐位等价 + 子集性质。

背景（2026-12-13 复算，见执行计划 M5）：`number_anchor_failed` 在 diag20 的
3 题上触发（T01/T58/T93），但**根因与文档假设不同**：

- T93（对抗题）：答案逐字复现题面可抽取数字「2019年」→ 属「引用用户输入」，
  本开关**能**修；
- T01/T58：题面写「13岁」「6000块」，2026-12-15 已把「岁」「块」「万」补进单位表，
  题面可抽取；开关与单位表组合后才能覆盖（单独开开关不够）。

反向守卫（最重要）：构造「题面说两年、答案编三年」的形态，必须**仍被拦**。
这是执行计划里 A3 假设（「豁免不会放过真编造」）的代码化。
"""
from __future__ import annotations

import pytest

from app.verify.anchor import (
    NUMBER_EXEMPT_ENV,
    check_numbers,
    extract_numbers,
    question_number_exempt_on,
)

# 真实条文措辞（简化但保留关键数字写法）
ART_188 = "向人民法院请求保护民事权利的诉讼时效期间为三年。"
ART_586 = "定金的数额由当事人约定；但是，不得超过主合同标的额的百分之二十。"
ART_585 = "当事人可以约定一方违约时应当根据违约情况向对方支付一定数额的违约金。"


# ---------------------------------------------------------------- 开关语义


def test_switch_off_by_default():
    assert question_number_exempt_on({}) is False
    assert question_number_exempt_on({NUMBER_EXEMPT_ENV: ""}) is False
    assert question_number_exempt_on({NUMBER_EXEMPT_ENV: "0"}) is False


@pytest.mark.parametrize("v", ["1", "true", "yes", "on"])
def test_switch_on_truthy(v):
    assert question_number_exempt_on({NUMBER_EXEMPT_ENV: v}) is True


# ---------------------------------------------------------------- 关闭态：逐位等价


def test_off_ignores_question_entirely():
    """关闭时传入 question 也不得影响结果（逐位等价于改动前）。"""
    answer = "你这笔2019年的借款，诉讼时效为三年。"
    q = "诉讼时效不是两年吗？我这笔2019年的借款…"
    assert check_numbers(answer, [ART_188], question=q) == check_numbers(answer, [ART_188])


def test_off_explicit_false_same_as_before():
    answer = "你这笔2019年的借款。"
    assert check_numbers(answer, [ART_188], exempt_question_numbers=False) == ["2019年"]


# ---------------------------------------------------------------- 正向：T93 类被豁免


def test_t93_shape_exempted():
    """T93 真实形态：答案复现题面的 2019年，条文里必然没有 → 豁免后不再判缺失。"""
    answer = "诉讼时效并非两年。你这笔2019年的借款，需从约定还款期限届满之日起算。"
    q = "诉讼时效不是两年吗？我这笔2019年的借款现在起诉肯定过时效了吧？"
    before = check_numbers(answer, [ART_188], exempt_question_numbers=False)
    after = check_numbers(answer, [ART_188], question=q, exempt_question_numbers=True)
    assert "2019年" in before, "未豁免时应判缺失（这是原缺陷）"
    assert after == [], f"豁免后不应再判缺失，实际 {after}"


def test_exempt_via_env(monkeypatch):
    monkeypatch.setenv(NUMBER_EXEMPT_ENV, "1")
    answer = "你这笔2019年的借款。"
    q = "我这笔2019年的借款"
    assert check_numbers(answer, [ART_188], question=q) == []


def test_expanded_units_and_order():
    """单位表补「岁/块/万」且「万元」必须优先于「万」。"""
    assert extract_numbers("100万元") == [("100万元", ("money", 1000000.0))]
    assert extract_numbers("14.3万") == [("14.3万", ("money", 143000.0))]
    assert extract_numbers("6000块") == [("6000块", ("money", 6000.0))]
    assert extract_numbers("13岁") == [("13岁", ("age", 13.0))]
    assert extract_numbers("第100条") == []
    assert check_numbers("21.6%", ["年化21.6万"], exempt_question_numbers=False) == ["21.6%"]


# ---------------------------------------------------------------- 反向：真编造必须仍被拦


def test_fabricated_number_still_blocked():
    """题面说两年（抽不出阿拉伯数字），答案编「21.6%」→ 必须仍被判缺失。"""
    q = "合同里写了逾期付款按日万分之六（年化21.6%），这个约定有效吗？"
    # 注意：题面里也有 21.6%，属「题面数字」→ 按设计应豁免；
    # 但答案里另有一个题面没有的数值时，必须仍被拦。
    answer2 = "按日万分之六计算，年化36.5%，明显过高。"
    missing = check_numbers(answer2, [ART_585], question=q, exempt_question_numbers=True)
    assert "36.5%" in missing, f"题面没有 36.5%，必须仍判缺失，实际 {missing}"
    # 题面也有的 21.6% 则应被豁免（正向对照）
    assert check_numbers("年化21.6%过高。", [ART_585], question=q, exempt_question_numbers=True) == []


def test_same_unit_different_value_not_exempted():
    """题面 2019年，答案编 2025年 → 同量纲但数值不同，不得豁免。

    ⚠️ 这条用例暴露了一个**既有缺陷**（非 P-3 引入）：`_canon` 把「年」×365
    折成「日」，2019年 = 736935 日，`rel_tol=0.01` ⇒ 容差 ±7369 日 ≈ ±20 年，
    于是「条文 2019年 / 答案 2025年」在**条文语料**那一路被判为同值。
    本项不在 P-3 范围内修它（方案外），但豁免逻辑**必须**用严格相等，
    否则豁免路径会继承这个 ±20 年容差，A3 假设立刻失守。
    """
    answer = "你这笔2025年的借款已过时效。"
    q = "我这笔2019年的借款"
    missing = check_numbers(answer, [ART_188], question=q, exempt_question_numbers=True)
    assert "2025年" in missing


def test_year_tolerance_is_preexisting_not_from_exempt():
    """钉住既有缺陷的边界：它存在于**条文语料**那一路，与豁免开关无关。"""
    # 条文语料里写 2019年、答案写 2025年 ⇒ 既有容差判为一致（缺陷）
    assert check_numbers("答案写2025年。", ["条文写2019年。"], exempt_question_numbers=False) == []
    # 相差超过 20 年才会被拦
    assert check_numbers("答案写1939年。", ["条文写2019年。"], exempt_question_numbers=False) == ["1939年"]


def test_different_unit_same_value_not_exempted():
    """题面 20%（ratio），答案写 20年（day）→ 量纲不同，不得豁免。"""
    answer = "定金超过20年的部分无效。"
    q = "定金数额不得超过30%"
    missing = check_numbers(answer, [ART_586], question=q, exempt_question_numbers=True)
    assert missing != []


def test_value_in_article_still_passes():
    """条文内确有一致出处的数值，无论开关如何都必须通过。"""
    answer = "不得超过主合同标的额的20%。"
    assert check_numbers(answer, [ART_586], exempt_question_numbers=False) == ["20%"]
    # 条文写「百分之二十」，阿拉伯数字 20% 不被条文语料匹配 —— 这是既有语义，不改
    # 但若条文原文含 20%，则应通过：
    art_with_num = "定金不得超过主合同标的额的20%。"
    assert check_numbers(answer, [art_with_num], exempt_question_numbers=True) == []


def test_chinese_numerals_never_extracted():
    """中文数字（两年/三年/百分之二十）本就不被 NUM_RE 抽取，开关不该改变这一点。"""
    assert extract_numbers("诉讼时效为三年，并非两年") == []
    answer = "诉讼时效为三年。"
    assert check_numbers(answer, [ART_188], exempt_question_numbers=True) == []


# ---------------------------------------------------------------- 子集性质


def test_exempt_is_strict_subset():
    """豁免后判缺失的集合，必须是豁免前集合的**子集**（收紧方向，不得新增指控）。"""
    cases = [
        ("你这笔2019年的借款，年化21.6%。", "我这笔2019年的借款，年化21.6%"),
        ("2025年借款，违约金36.5%。", "2019年借款，违约金21.6%"),
        ("按日万分之六，年化21.6%。", "按日万分之六，年化21.6%"),
    ]
    for answer, q in cases:
        before = set(check_numbers(answer, [ART_188, ART_585], exempt_question_numbers=False))
        after = set(
            check_numbers(answer, [ART_188, ART_585], question=q, exempt_question_numbers=True)
        )
        assert after <= before, f"豁免新增了指控：{after - before}（答案={answer} 题面={q}）"


# ---------------------------------------------------------------- 已知不覆盖（防误信）


def test_t01_t58_shape_covered_after_unit_expansion():
    """T01/T58 类在单位表补齐后由开关覆盖；关闭豁免仍按原规则判缺失。"""
    answer = "你13周岁的儿子属于限制民事行为能力人，充值6000元应看是否与其年龄相适应。"
    q = "我13岁的儿子偷用我的手机给游戏充了将近6000块。"
    assert extract_numbers(q)  # 单位表已含「岁」「块」
    off = check_numbers(answer, [ART_188], question=q, exempt_question_numbers=False)
    assert "13周岁" in off and "6000元" in off
    on = check_numbers(answer, [ART_188], question=q, exempt_question_numbers=True)
    assert "13周岁" not in on and "6000元" not in on
