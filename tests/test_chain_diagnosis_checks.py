# -*- coding: utf-8 -*-
"""三层核验的诊断必须登记进 verdict.checks，否则引擎会把打回看成没有原因。

回归背景（2026-11-16，T46 三次串行单题探针，v10 + 四开关 + JSON_MODE，
prompt_fingerprint=8eae43e2 / 4179 字符）：两次 give_up 的 verify 序列都是
attempt1/2/3 只写 refs:4 / refs:5，没有任何 chain:* —— 链上明明算出了
chain:repair 与定向反馈，却只写进 VerdictResult.chain。引擎读的是
verdict.checks，于是 repeat_is_unrecoverable() 判为「无任何可执行修复方向」，
走 repeated_answer 提前收口（113 字符模板），把定向反馈整段丢掉。

反事实：删掉 verdict.py 里那句 res.checks.extend(report.checks)，本文件第三条
立刻变红；前两条仍绿 —— 它们钉的是引擎语义与修复映射表，不是登记动作本身。
"""
from __future__ import annotations

import inspect

from app.loop import discipline, engine, repair
from app.verify import verdict as vmod


def test_chain_reason_is_not_unrecoverable():
    """chain:* 是有内容的具体原因，引擎不得据此提前判死（R-11 反事实）。"""
    assert engine.repeat_is_unrecoverable(["refs:5", "chain:repair"]) is False
    assert engine.repeat_is_unrecoverable(["refs:5", "chain:masking_risk"]) is False
    # 只有 refs 信息项时仍按「无具体原因」处理：这是 R-11 保留的既有语义。
    assert engine.repeat_is_unrecoverable(["refs:5"]) is True


def test_chain_maps_to_citation_repair_action():
    """chain 打回要落成一个确定动作（改引用与论证映射），而不是空计划。"""
    assert repair.classify_from_checks(["chain:repair"], 5) == (
        discipline.DEFECT_CITATION_MISMATCH,
    )
    assert repair.classify_from_checks(["refs:5", "chain:repair"], 5) == (
        discipline.DEFECT_CITATION_MISMATCH,
    )
    # refs:N 仍是信息项，不映射成任何缺陷。
    assert repair.classify_from_checks(["refs:5"], 5) == ()


def test_chain_repair_is_registered_in_checks():
    """verify 的 chain_repair 分支必须把链的诊断登记进 res.checks。

    用源码断言而不是端到端调用 Verifier：跑满 run_anchor 需要真实索引，
    而这里要钉的只是「登记」这一个动作；链的判定逻辑与端到端行为分别由
    tests/test_citation_chain.py 与 T46 单题探针覆盖。
    """
    src = inspect.getsource(vmod)
    assert "res.chain = list(report.checks)" in src
    assert "res.checks.extend(report.checks)" in src
    repair_branch = src.split('if report.verdict == "repair":', 1)
    assert len(repair_branch) == 2, "chain_repair 分支不见了"
    body = repair_branch[1].split('if report.verdict == "partial":', 1)[0]
    assert "res.checks.extend(report.checks)" in body, "链的诊断只在 partial 侧登记，repair 侧仍沉默"
