# -*- coding: utf-8 -*-
'''确定性重试收口（默认关）：把「已无修复方向」的重试从耗满预算改成可归因终局。

为什么要它（reports/重试机制-诊断与下一步-2026-12-09.md 第 3 节的轨迹取证）
--------------------------------------------------------------------
94 个 session 反复提交同一打回原因：`('refs:0','no_citation')` 40 次、
`('refs:7','too_many_refs:7')` 一类 20 次、`no_answer_claim` / `empty_answer` 12 次。
v12 的 token 比 v5 高约 20%，答案字数反而短 9.5%，增量全部来自这些重写轮次。
模型在拿到定向 rescue 消息后仍提交同样缺陷的答案，说明它对该 check 无响应能力，
再重试只是烧 token —— 这不是提示词问题，继续叠提示词已被同一份报告证伪。

为什么不直接复用 refusal.zero_cite_early_exit（M5 三要素与门）
------------------------------------------------------------
本轮用真实函数跑的矩阵（零配额探针，见对话记录）：
  repeated_answers 取 0 或 1 时 zero_cite_early_exit 恒为 False；
  只有 streak>=3 且 repeated>=2 且 no_progress>=1 才为 True。
而引擎在 attempts >= 1 + verify_max_retries(3)（第 4 次打回）即 retry_exhausted。
两者叠加的后果：3 次零引用打回之内必然先撞重试上限，早退门一次也走不到；
且模型多数轮次交的是「改过的不同文本」，repeated_answers 恒为 0。
故本模块不依赖「答案逐字相同」这一指纹，只按打回原因连续出现计数。

三条纪律
--------
1. 默认关：未设 CIVIL_QA_RETRY_STOP 时 switch_on() 为假，引擎完全不走本模块，
   关闭态 rounds / tokens / checks 与改动前逐位相同（守卫 tests/test_retry_stop.py）。
2. 只收窄重试，不放松验收：终局仍是 give_up（「零引用不放行」纪律不变），
   只是把 retry_exhausted 换成可归因的 *_UNCONVERGED，并附已检索条文清单。
3. 不新造 reason_code：复用 refusal 的两个既有常量与 structured_failure_answer，
   避免第二套文案随版本漂移。

阈值为什么下限是 2
------------------
第 1 次打回必须让 no_citation_rescue 与合并引用指引把定向提示真正发出去
（2026-11-15 R-11：提前收口会抢在补救分支之前 return，A7 臂 T04/T06/T08/T49/T64
五题被 113 字符模板顶掉）。所以任何配置都不能把阈值压到 1。
'''
from __future__ import annotations

import os
from collections.abc import Mapping

from . import refusal

SWITCH_ENV = 'CIVIL_QA_RETRY_STOP'
ZERO_CITE_STREAK_ENV = 'CIVIL_QA_RETRY_STOP_ZERO_CITE_STREAK'
REF_OVERLIMIT_STREAK_ENV = 'CIVIL_QA_RETRY_STOP_REF_OVERLIMIT_STREAK'

#: 连续打回次数阈值默认值。2 = 补救提示至少发过一次（见模块 docstring）。
DEFAULT_ZERO_CITE_STREAK = 2
DEFAULT_REF_OVERLIMIT_STREAK = 2

#: 硬下限：任何配置都不能把阈值压到 1，否则收口会抢在补救分支之前。
MIN_STREAK = 2

_TRUTHY = frozenset({'1', 'true', 'yes', 'on'})


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    '''开关是否打开。默认 False（未设真值即关）。'''
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, '')).strip().lower() in _TRUTHY


def _streak(raw, default: int) -> int:
    '''读阈值：非法或越界一律回退默认值，且不得低于 MIN_STREAK。

    不做「非法就当 0」那种降级：0 会让门在第一次打回就触发，
    形态与 MIN_STREAK 的纪律正好相反，而且这种失效是静默的。
    '''
    txt = str(raw or '').strip()
    if not txt:
        return default
    try:
        v = int(txt)
    except (TypeError, ValueError):
        return default
    return max(MIN_STREAK, v)


def thresholds(env: Mapping[str, str] | None = None) -> tuple[int, int]:
    '''返回 (零引用阈值, 引用超限阈值)。两者彼此独立，便于单变量归因。'''
    src = os.environ if env is None else env
    return (
        _streak(src.get(ZERO_CITE_STREAK_ENV), DEFAULT_ZERO_CITE_STREAK),
        _streak(src.get(REF_OVERLIMIT_STREAK_ENV), DEFAULT_REF_OVERLIMIT_STREAK),
    )


def stop_reason(
    no_cite_streak: int,
    ref_overlimit_streak: int,
    *,
    zero_cite_threshold: int = DEFAULT_ZERO_CITE_STREAK,
    ref_overlimit_threshold: int = DEFAULT_REF_OVERLIMIT_STREAK,
) -> str | None:
    '''按「连续同类打回」给出收口 reason_code；不该收口返回 None。

    纯函数、无状态：同输入恒同输出，守卫可直接断言真值矩阵。
    两个原因互斥（一次打回只有一个主因），零引用优先 —— 它是「答案没有任何
    可核验依据」这一更严格的形态，归因不该被引用条数问题盖掉。
    '''
    zt = max(MIN_STREAK, int(zero_cite_threshold))
    rt = max(MIN_STREAK, int(ref_overlimit_threshold))
    if no_cite_streak >= zt:
        return refusal.CODE_ZERO_CITATION_UNCONVERGED
    if ref_overlimit_streak >= rt:
        return refusal.CODE_REF_OVERLIMIT_UNCONVERGED
    return None


def terminal_answer(reason_code: str, evidence_ids=None) -> str:
    '''收口终局正文：复用 refusal 的结构化失败答复（可归因 + 可核对）。

    不另写一套文案：同一套口径（reason_code 机器可聚合、条文清单供人工核对）
    在 M5 已过验收，重复实现只会让两处文案随版本漂移。
    '''
    return refusal.structured_failure_answer(reason_code, list(evidence_ids or []))
