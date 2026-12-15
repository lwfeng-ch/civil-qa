# -*- coding: utf-8 -*-
"""P0-1 守卫：数值打回反馈按「是否来自用户陈述」拆分（默认关）。

缺陷事实（2026-12-13 端到端实测，`reports/20题端到端实测-团队模式-2026-12-13.md` P0-A）：
3/20 题触发 `number_anchor_failed` 后，重试答案的阿拉伯数字集合**全部变为空**
（T58 `['13周岁','6000元']`→`[]`、T01 `['13周岁']`→`[]`、T93 `['2019年']`→`[]`），
字数分别少 29/34/35 字，而三题**仍全部 passed**——指标看不见这次信息丢失。

旧反馈的病灶是最后半句「或删除无出处的数值」：它把「数值来自用户陈述」与
「模型编造数值」混为一谈，模型只能选最省事的删除。

本文件钉住四件事：
1. **关闭态逐字相同**（这是本仓库所有实验性改动的硬纪律）；
2. 打开后：来自题面的数值被明确要求**保留**，未在题面出现的仍要求**核对/删除**；
3. 判定语义**不变**：`number_anchor_failed` 仍照常触发（本修复只改措辞）；
4. `_from_user_statement` 用**数字字面量**匹配而非 `extract_numbers`
   ——否则 T01/T58（题面「13岁」「6000块」抽不出数字）会恒判「不来自题面」，修复失效。
"""
from __future__ import annotations

import pytest

from app.verify.verdict import (
    NUMBER_FEEDBACK_SPLIT_ENV,
    _from_user_statement,
    _number_anchor_feedback,
    number_feedback_split_on,
)

#: 改动前（HEAD）的原文，逐字抄录，用于钉「关闭态逐字相同」。
LEGACY = (
    "［验收反馈］以下数值在被引条文中找不到出处：{}。"
    "请核对金额、期限、比例是否与条文原文一致，或删除无出处的数值。"
)


# ---------------------------------------------------------------- 开关语义


def test_switch_off_by_default():
    assert number_feedback_split_on({}) is False
    assert number_feedback_split_on({NUMBER_FEEDBACK_SPLIT_ENV: ""}) is False
    assert number_feedback_split_on({NUMBER_FEEDBACK_SPLIT_ENV: "0"}) is False
    assert number_feedback_split_on({NUMBER_FEEDBACK_SPLIT_ENV: "off"}) is False


@pytest.mark.parametrize("v", ["1", "true", "TRUE", "yes", "on", " On "])
def test_switch_on_truthy(v):
    assert number_feedback_split_on({NUMBER_FEEDBACK_SPLIT_ENV: v}) is True


# ---------------------------------------------------------------- 关闭态：逐字相同


@pytest.mark.parametrize(
    ("nums", "missing", "question"),
    [
        ("13周岁", ["13周岁"], "我13岁的儿子偷用我的手机"),
        ("13周岁、6000元", ["13周岁", "6000元"], "充了6000块"),
        ("2019年", ["2019年"], "我这笔2019年的借款"),
        ("21.6%", ["21.6%"], "按日万分之六"),
    ],
)
def test_off_is_bitwise_identical(monkeypatch, nums, missing, question):
    """关闭态必须与改动前**逐字相同**，不得多一个字、少一个标点。"""
    monkeypatch.delenv(NUMBER_FEEDBACK_SPLIT_ENV, raising=False)
    assert _number_anchor_feedback(nums, missing, question) == LEGACY.format(nums)


# ---------------------------------------------------------------- 打开态：两类分开说


def test_on_marks_user_statement_as_keep(monkeypatch):
    monkeypatch.setenv(NUMBER_FEEDBACK_SPLIT_ENV, "1")
    fb = _number_anchor_feedback("13周岁、6000元", ["13周岁", "6000元"], "13岁孩子充了6000块")
    assert "必须保留" in fb
    assert "你所述" in fb
    assert "不要删除" in fb


def test_on_still_asks_to_verify_unknown_numbers(monkeypatch):
    """未在题面出现的数值，仍要求核对/删除——不得因新文案放松校验。"""
    monkeypatch.setenv(NUMBER_FEEDBACK_SPLIT_ENV, "1")
    fb = _number_anchor_feedback("21.6%", ["21.6%"], "按日万分之六")
    assert "21.6%" in fb
    assert "未在题面出现" in fb
    assert "确无出处且非用户陈述的，才应删除或改正" in fb


def test_on_mixed_case_splits_correctly(monkeypatch):
    monkeypatch.setenv(NUMBER_FEEDBACK_SPLIT_ENV, "1")
    fb = _number_anchor_feedback(
        "2019年、21.6%", ["2019年", "21.6%"], "我这笔2019年的借款，约定日万分之六"
    )
    # 2019 在题面 → 保留组；21.6 不在题面 → 核对组
    assert "2019年" in fb and "必须保留" in fb
    assert "21.6%" in fb and "未在题面出现" in fb


def test_on_always_forbids_deleting_user_facts(monkeypatch):
    monkeypatch.setenv(NUMBER_FEEDBACK_SPLIT_ENV, "1")
    fb = _number_anchor_feedback("13周岁", ["13周岁"], "13岁的儿子")
    assert "不要为了通过校验而删掉用户提供的事实数字" in fb


# ---------------------------------------------------------------- 数字字面量匹配（关键设计）


@pytest.mark.parametrize(
    ("num", "question", "expected"),
    [
        # T01/T58 形态：题面「13岁」「6000块」，字面量匹配得到
        ("13周岁", "我13岁的儿子", True),
        ("6000元", "充了6000块", True),
        # T93 形态
        ("2019年", "我这笔2019年的借款", True),
        # 题面没有的数字 → 不豁免
        ("21.6%", "按日万分之六", False),
        ("36.5%", "按日万分之六", False),
        # 题面有 13，但答案写的是 130（字面量包含但语义不同）
        ("1300元", "我13岁", False),
        # 空值
        ("", "题面", False),
    ],
)
def test_from_user_statement_literal_match(num, question, expected):
    assert _from_user_statement(num, question) is expected


def test_from_user_uses_literal_not_extract_numbers():
    """必须证明：字面量匹配独立于 extract_numbers，不依赖量纲抽取结果。

    历史背景：旧版 `NUM_RE` 没有「岁」「块」，题面抽不出数字，若改成量纲比对
    会让 T01/T58 恒判 False。2026-12-15 已补单位表，此处改为断言字面量匹配
    本身仍成立（并且不会把题面没有的数值误判为来自题面）。
    """
    from app.verify.anchor import extract_numbers

    q = "我13岁的儿子偷用我的手机给游戏充了将近6000块"
    # 单位表已补齐，题面现在可以抽取；这不影响 `_from_user_statement` 的字面量语义。
    assert {raw for raw, _ in extract_numbers(q)} == {"13岁", "6000块"}
    assert _from_user_statement("13周岁", q) is True
    assert _from_user_statement("6000元", q) is True
    assert _from_user_statement("2019年", q) is False


# ---------------------------------------------------------------- 判定语义不变


def test_verdict_still_triggers_when_on(monkeypatch):
    """打开新文案后，`number_anchor_failed` 仍必须照常触发、仍返回 retry。"""
    from app.config import VerifyConfig
    from app.corpus.parser import Article
    from app.verify.verdict import Verifier

    class _Stub:
        def __init__(self, arts):
            self.by_no = {a.article_no: a for a in arts}
            self.by_id = {a.id: a for a in arts}

        def exists(self, law_abbr, no):
            a = self.by_no.get(no)
            return a is not None and a.law_abbr == law_abbr

        def get(self, aid):
            return self.by_id.get(aid)

        def law_of_no(self, no):
            return "民法典"

    art = Article(
        law="中华人民共和国民法典",
        law_abbr="民法典",
        article_no=188,
        article_no_cn="188",
        text="向人民法院请求保护民事权利的诉讼时效期间为三年。",
    )
    monkeypatch.setenv(NUMBER_FEEDBACK_SPLIT_ENV, "1")
    v = Verifier(_Stub([art]), VerifyConfig())
    res = v.verify(
        "你这笔2019年的借款已过时效。<ref id=\"《民法典》#第188条\"/>",
        evidence_ids={"《民法典》#第188条"},
        ever_searched=True,
        question="我这笔2019年的借款",
    )
    assert res.status == "retry"
    assert res.step == "number_anchor"
    assert "number_anchor_failed" in res.checks
    assert res.missing_numbers == ["2019年"]
    # 且反馈确实走了新文案
    assert "必须保留" in res.feedback
