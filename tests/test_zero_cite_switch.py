# -*- coding: utf-8 -*-
"""零引用早退门的开关解析守卫（2026-12-09 修静默失效）。

背景：引擎原先用 ``refusal.switch_on()`` 判定零引用早退门，而它只读
``CIVIL_QA_REFUSAL_TIERS``；文档 / design.md / tasks.md / 实验执行清单里使用的
``CIVIL_QA_ZERO_CITE_EARLY_EXIT`` 在代码中**没有任何读取点**——
按文档设变量，门不开且不报错。三个实验脚本之所以「看起来能用」，
只因它们同时设了 ``CIVIL_QA_REFUSAL_TIERS``。

本文件守四件事：
1. 文档那条 ``CIVIL_QA_ZERO_CITE_EARLY_EXIT`` 现在**真的**能开门；
2. 老路径 ``CIVIL_QA_REFUSAL_TIERS`` **行为不变**（向后兼容，历史跑批仍可解释）；
3. 默认必须是关（未设任何真值即不开）；
4. 引擎确实改用了专用解析器 —— 否则文档路径会再次静默失效。
"""
from __future__ import annotations

import inspect

from app.loop import engine as engine_mod
from app.loop import refusal


# ---------------------------------------------------------------- 开与关


def test_off_by_default():
    assert refusal.zero_cite_switch_on({}) is False


def test_documented_env_alone_opens_gate():
    """这条用例就是本次修复的本体：只设文档里那个变量也必须开门。"""
    assert refusal.ZERO_CITE_EARLY_EXIT_ENV == "CIVIL_QA_ZERO_CITE_EARLY_EXIT"
    assert refusal.zero_cite_switch_on({refusal.ZERO_CITE_EARLY_EXIT_ENV: "1"}) is True


def test_legacy_env_still_opens_gate():
    """老路径必须继续有效：既有跑批只设 REFUSAL_TIERS。"""
    assert refusal.SWITCH_ENV == "CIVIL_QA_REFUSAL_TIERS"
    assert refusal.zero_cite_switch_on({refusal.SWITCH_ENV: "1"}) is True


def test_both_envs_together_is_same_as_either():
    both = {refusal.SWITCH_ENV: "1", refusal.ZERO_CITE_EARLY_EXIT_ENV: "1"}
    assert refusal.zero_cite_switch_on(both) is True


def test_two_env_names_are_distinct_constants():
    """两个常量必须不同名：同名会让「静默失效」无从诊断。"""
    assert refusal.SWITCH_ENV != refusal.ZERO_CITE_EARLY_EXIT_ENV


# ---------------------------------------------------------------- 真值别名


def test_truthy_aliases_are_accepted():
    for v in ("1", "true", "TRUE", "yes", "on"):
        assert refusal.zero_cite_switch_on({refusal.ZERO_CITE_EARLY_EXIT_ENV: v}) is True, v


def test_falsy_values_do_not_open_gate():
    for v in ("", "  ", "0", "off", "no", "false", "disabled"):
        assert refusal.zero_cite_switch_on({refusal.ZERO_CITE_EARLY_EXIT_ENV: v}) is False, v


def test_unrelated_env_does_not_open_gate():
    """任何其它变量都不得意外开门（防止再出现一个「看起来能用」的路径）。"""
    assert refusal.zero_cite_switch_on({"CIVIL_QA_PROMPT": "v5", "CIVIL_QA_REF_BUDGET": "1"}) is False


# ---------------------------------------------------------------- 引擎接线


def test_engine_zero_cite_gate_uses_dedicated_resolver():
    """守卫「引擎别再退回 switch_on()」——退回即文档路径重新失效。"""
    src = inspect.getsource(engine_mod)
    assert "refusal.zero_cite_switch_on()" in src, (
        "零引用早退门必须调用 zero_cite_switch_on()，否则 "
        "CIVIL_QA_ZERO_CITE_EARLY_EXIT 会再次静默失效"
    )


def test_early_exit_still_requires_three_factors():
    """修开关不得放宽判定：三要素与门的语义一个字都不动。"""
    f = refusal.zero_cite_early_exit
    assert f(3, 2, 1) is True
    assert f(2, 2, 1) is False
    assert f(3, 1, 1) is False
    assert f(3, 2, 0) is False


def test_no_citation_stays_out_of_repeat_unrecoverable():
    """2026-11-15 的教训必须仍然成立：首次 no_citation 不得被提前判死。"""
    assert "no_citation" not in engine_mod.REPEAT_UNRECOVERABLE_CHECKS
    assert engine_mod.repeat_is_unrecoverable(["no_citation"]) is False
