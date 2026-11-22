# -*- coding: utf-8 -*-
'''R-11 守卫：`no_citation` 是可修缺陷，不得被「提前收口」抢收。

背景（2026-11-15 A7 臂实测，12 题同配置）：5 道非 passed 题（T04/T06/T08/T49/T64）
全部 `status=give_up` + `checks=['repeated_answer']` + `ans_len=113`，存盘正文就是
`engine.py` 的 give_up 模板本身。归因：`no_citation` 被当成「泛化原因」，
于是「答案逐字未变」时在 `no_citation_rescue` 之前就 return —— 唯一带专用补救动作
的那条 check 永远拿不到补救提示。

反事实：把 `no_citation` 放回 `REPEAT_UNRECOVERABLE_CHECKS`，本文件第一条立刻变红。
'''
from __future__ import annotations

from app.loop import engine


def test_no_citation_is_recoverable():
    '''零引用是唯一带专用补救动作的 check，不得计入「不可修」。'''
    assert "no_citation" not in engine.REPEAT_UNRECOVERABLE_CHECKS
    assert engine.repeat_is_unrecoverable(["no_citation"]) is False


def test_generic_only_is_unrecoverable():
    '''只有泛化原因（空答案 / 未检索即称无答案）才允许提前收口。'''
    assert engine.repeat_is_unrecoverable(["no_answer_claim"]) is True
    assert engine.repeat_is_unrecoverable(["empty_answer", "no_answer_claim"]) is True
    assert engine.repeat_is_unrecoverable([]) is True


def test_specific_reason_keeps_diagnosis():
    '''带具体原因的 check 必须保留诊断信息，不得被粗粒度信号抹平。'''
    for checks in (
        ["dangling_stripped:2"],
        ["number_anchor"],
        ["repealed"],
        ["no_citation", "dangling_stripped:1"],
    ):
        assert engine.repeat_is_unrecoverable(checks) is False, checks


def test_refs_marker_is_not_a_reason():
    '''`refs:N` 是引用数量信息项，不构成拒绝原因（`too_many_refs:N` 才是）。'''
    assert engine.repeat_is_unrecoverable(["refs:7"]) is True
    assert engine.repeat_is_unrecoverable(["refs:7", "no_citation"]) is False
