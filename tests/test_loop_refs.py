# -*- coding: utf-8 -*-
'''引用数量（refbudget）的守卫：默认关、上限夹到 verify.max_refs、只删引用不动正文。

max_refs=6 的唯一硬执行点是 app/verify/verdict.py:208（超限即打回），
本模块在 verify 之前做确定性去重与裁剪；关掉时答案字符串逐位不变。
反事实：删掉 engine 里那段 `if budget is not None` 分支，最后一条测试变红。
'''
from __future__ import annotations

import inspect

from app.loop import refbudget
from app.loop.engine import Engine


def test_switch_defaults_off():
    assert refbudget.switch_on({}) is False
    assert refbudget.budget_from_env(6, env={}) is None
    assert refbudget.budget_from_env(6, env={refbudget.SWITCH_ENV: '0'}) is None


def test_defaults_come_from_measured_convergence():
    assert refbudget.DEFAULT_MAX_CORE_REFS == 6
    assert refbudget.DEFAULT_MAX_TOTAL_REFS == 7


def test_budget_is_clamped_to_verify_max_refs():
    clamped = refbudget.budget_from_env(6, env={refbudget.SWITCH_ENV: '1'})
    assert clamped == refbudget.CitationBudget(core=6, total=6)
    unlimited = refbudget.budget_from_env(0, env={refbudget.SWITCH_ENV: '1'})
    assert unlimited == refbudget.CitationBudget(core=6, total=7)


def test_budget_reads_overrides_from_env():
    env = {
        refbudget.SWITCH_ENV: '1',
        refbudget.CORE_ENV: '3',
        refbudget.TOTAL_ENV: '4',
    }
    assert refbudget.budget_from_env(10, env=env) == refbudget.CitationBudget(core=3, total=4)
    bad = {refbudget.SWITCH_ENV: '1', refbudget.CORE_ENV: 'x', refbudget.TOTAL_ENV: '-2'}
    parsed = refbudget.budget_from_env(10, env=bad)
    assert parsed == refbudget.CitationBudget(core=6, total=10)


def test_trim_dedupes_and_drops_beyond_total():
    answer = ''.join(f'<ref id="A{i}"/>' for i in range(8)) + '正文'
    result = refbudget.trim_answer(answer, refbudget.CitationBudget(core=6, total=6))
    assert result.before == 8
    assert result.after == 6
    assert result.answer.count('<ref') == 6
    assert result.dropped == ('A6', 'A7')
    assert '正文' in result.answer


def test_trim_is_bit_identical_within_budget():
    answer = '依据<ref id="A0"/>应当返还。'
    result = refbudget.trim_answer(answer, refbudget.CitationBudget(core=6, total=6))
    assert result.changed is False
    assert result.answer == answer


def test_trim_only_touches_ref_tags():
    answer = '甲<ref id="A0"/>乙<ref id="A1"/>丙'
    result = refbudget.trim_answer(answer, refbudget.CitationBudget(core=1, total=1))
    assert 'A1' not in result.answer
    for ch in ('甲', '乙', '丙'):
        assert ch in result.answer


def test_trim_counts_distinct_ids():
    answer = '<ref id="A0"/><ref id="A0"/><ref id="A0"/>'
    result = refbudget.trim_answer(answer, refbudget.CitationBudget(core=6, total=6))
    assert result.before == 1
    assert result.after == 1
    assert result.deduped == 2
    assert result.answer.count('<ref') == 1


def test_engine_trims_before_verify():
    src = inspect.getsource(Engine._run)
    assert 'refbudget.trim_answer(answer_for_verify, budget)' in src
    assert src.index('refbudget.trim_answer') < src.index('self.verifier.verify')
    assert 'if budget is not None' in src
