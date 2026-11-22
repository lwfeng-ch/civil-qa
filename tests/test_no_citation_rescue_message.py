# -*- coding: utf-8 -*-
"""`no_citation` 补救提示必须并列给出可引条文清单（可执行性，不放松校验）。

回归背景（2026-11-16，从轨迹取回真实答案 + `extract_refs()` 直接数）：
A12 里 4 道 `no_citation` 失败题的失败轮答案是「可以要求返还」**6 字符**、四轮逐字相同、
0 引用、`第`/`条` 都不出现；T06 29 字符、T08 48–54 字符。同题**通过**轮是
329 / 312 / 393 字符、4 / 2 / 5 条引用。故这不是「抽取器认不出写法」，而是**输出塌缩**；
旧提示只说「只能引用证据池中已出现的条文」却不列池里有什么，塌缩后的模型拿不到可抄目标。

计数口径（第一版守卫在这里写错过）：提示词里固定那句指令本身写着占位示例
`<ref id="《民法典》#第N条"/>`，所以 `text.count("<ref id=")` 永远多 1。
清单行才是「列出的条号」，判据统一用 `_LISTED = "- <ref id="`。

反事实：把 `no_citation_rescue_message` 的 `block` 去掉（回到旧文案），本文件第一条立刻变红。
"""
from __future__ import annotations

import inspect

from app.loop import engine

#: 清单行的唯一前缀：占位示例是 `<ref id=…` 但不在行首，不会被这里计入。
_LISTED = "- <ref id="

IDS = [
    "《民法典》#第577条",
    "《民法典》#第586条",
    "《民法典》#第587条",
]


def test_message_lists_available_refs_when_pool_not_empty():
    """池非空时必须列出可抄的 `<ref id="…"/>` 清单。"""
    text = engine.no_citation_rescue_message(IDS)
    for aid in IDS:
        assert f'<ref id="{aid}"/>' in text, aid
    assert text.count(_LISTED) == len(IDS)
    assert "可直接引用" in text
    assert "不要编造新条号" in text


def test_message_caps_list_and_says_how_many_left():
    """超限时只列 limit 条，并说明还有多少条未列出（不静默截断）。"""
    many = [f"《民法典》#第{n}条" for n in range(1, 21)]
    text = engine.no_citation_rescue_message(many, limit=5)
    assert text.count(_LISTED) == 5
    assert "另有 15 条未列出" in text
    # 反向：恰好等于 limit 时不得出现「另有」这句废话。
    exact = engine.no_citation_rescue_message(many[:5], limit=5)
    assert exact.count(_LISTED) == 5
    assert "另有" not in exact


def test_empty_pool_asks_for_search_and_never_invents_a_ref():
    """池空时要求先检索，且不得列出任何具体条号（否则等于诱导编造）。"""
    for empty in ((), [], None):
        text = engine.no_citation_rescue_message(empty)
        assert "证据池为空" in text
        assert "submit_plan" in text and "search_knowledge" in text
        # 没有任何清单行 = 没给出可抄的条号；占位示例不算「给出条号」。
        assert _LISTED not in text
        for aid in IDS:
            assert aid not in text, aid


def test_two_hard_requirements_are_kept():
    """「保留完整论证」与「逐条补引用」两条硬要求不得被这次改动挤掉。"""
    text = engine.no_citation_rescue_message(IDS)
    assert "保留完整论证" in text
    assert "不要把答案缩短成一句结论" in text
    assert "为每条规范性论断补上引用" in text
    assert "只能引用本轮证据池中已出现的条文" in text


def test_message_never_asks_to_delete_argumentation():
    """反向守卫：提示里不得出现任何「删减论证」类指令 —— 那与硬要求自相矛盾。"""
    text = engine.no_citation_rescue_message(IDS)
    for bad in ("删掉论证", "缩减答案", "只保留结论", "省略论证"):
        assert bad not in text, bad


def test_branch_uses_helper_and_traces_offered():
    """源码级守卫：分支必须调用该函数，并把 offered / prev_chars 写进轨迹（否则无法复盘）。"""
    src = inspect.getsource(engine)
    assert "no_citation_rescue_message(\n" in src
    assert "offered=min(len(avail), NO_CITATION_OFFER_LIMIT)" in src
    assert "prev_chars=prev_chars" in src
    # 可引条文必须按条号排序，不能用 set 顺序（否则同配置两次运行的提示词会漂移）。
    assert "sorted(pool.items.values(), key=lambda x: x.article_no)" in src


def test_first_attempt_is_not_escalated():
    """第 1 次打回不升级：与旧行为逐位相同，避免把首次打回变成额外说教。"""
    text = engine.no_citation_rescue_message(IDS, attempt=1, prev_chars=6, evidence=31)
    assert "升级提示" not in text
    assert engine.escalation_block(1, 6, 31) == ""


def test_second_attempt_escalates_with_checkable_facts():
    """第 2 次起必须点名可核对的事实，并给出三条可执行硬指令。

    机制依据（2026-11-16）：轨迹里塌缩轮次是 `offered=12`、`evidence=28–31`
    仍连续四轮 `refs:0` —— 「给了清单也不改」，故升级为「换做法」。
    """
    text = engine.no_citation_rescue_message(IDS, attempt=2, prev_chars=29, evidence=31)
    assert "升级提示" in text and "第 2 次" in text
    assert "上一轮正文 29 字符" in text
    assert "本轮证据池已有 31 条条文" in text
    assert "不得原样重交" in text
    assert "一个 <ref/> 都没有" in text
    assert "只做插入" in text
    assert "submit_plan" in text and "search_knowledge" in text
    # 升级后仍必须保留可引清单与两条硬要求，不得互相挤掉。
    assert text.count(_LISTED) == len(IDS)
    assert "保留完整论证" in text


def test_escalation_branches_by_answer_length():
    """诊断必须按实测分型：226–315 字（论证已有、零条号）与 29–40 字（被压成结论句）修法不同。

    取证（2026-11-16，`reports/_tmp/collapse_by_tokens.py`，按 (题面, tokens) 双条件配对）：
    A14 的 T09 `prev_chars` 是 226/232/295/315，A14b 的 T05/T06 是 29/34/40 —— 两种形态
    同时存在。旧文案一律写「不少于 200 字」，对前者是打偏（它本来就有 226 字），
    模型读到「已达标」不会去补条号。这就是 A14/A14b 塌缩未减少、token 反涨 25% 的成因。
    """
    long_text = engine.escalation_block(2, 226, 28)
    assert "写得短" in long_text and "一个 <ref/> 都没有" in long_text
    assert "不少于 200 字" not in long_text
    short_text = engine.escalation_block(2, 29, 31)
    assert "被压缩成了结论句" in short_text and "一个 <ref/> 都没有" in short_text
    assert long_text != short_text, "两种形态必须给出不同诊断，否则又是同一句无效指令"


def test_long_collapse_switches_to_citation_requirement():
    """长塌缩（226 字仍零条号）必须换成「逐条挂条号」，不能再要求写长。

    实测依据（2026-11-16，取 A14 的 T09 真实 submit_answer 正文）：
    四轮 226 / 232 / 295 / 315 字，`extract_refs()` 全 0，连「第」字都不出现，
    而「结论 / 依据 / 适用分析 / 责任后果 / 例外与限制」结构齐全。
    故「正文不少于 200 字」对它是错配指令。
    """
    text = engine.no_citation_rescue_message(IDS, attempt=2, prev_chars=226, evidence=28)
    # 断言取实现里的真实措辞（第一版我按「没落地的那一版」写，措辞对不上而误红，
    # 这里改为对实现的语义断言：长形态不要求写长、要求只做插入）。
    assert "一个 <ref/> 都没有" in text
    assert "也不要重写论证" in text
    assert "只做插入" in text
    assert "不少于 200 字" not in text
    assert text.count(_LISTED) == len(IDS)
    # 阈值必须引用常量：硬编码的两个数一旦漂移，长短形态就会串档。
    assert engine.LONG_COLLAPSE_CHARS == 100


def test_short_collapse_keeps_skeleton_and_length_floor():
    """短塌缩（29–40 字逐字重交）仍走骨架 + 长度下限那条指令。"""
    text = engine.escalation_block(attempt=2, prev_chars=34, evidence=31)
    assert "不少于 200 字" in text
    assert "骨架" in text
    assert "一个条号都没有" not in text


def test_escalation_without_facts_does_not_print_none():
    """参数缺省时不得把 None 印进提示（那会让模型读到无意义字符串）。"""
    text = engine.escalation_block(attempt=3)
    assert "升级提示" in text and "第 3 次" in text
    assert "None" not in text