# -*- coding: utf-8 -*-
"""主体一致性软检查（原型，默认关）。

背景（2026-11-24 人工质检，`reports/答案质量人工质检-2026-11-24.md`）：
- **T47**「学校号召家长帮忙搬书，家长受伤」被答成第 1198/1199/1200 条
  （教育机构对**学生**的责任），还反问用户「您受伤时是否无民事行为能力人」；
- 该答案 **passed**：引用真实存在、条文号锚定全过、precision 也非零。
  现有指标（precision / recall / kp / 锚定）**没有任何一项**检查「条文主体是否匹配当事人」。

本模块只做**诊断**：题面主体是成年人（受害人自称「我」且有成年角色信号），
而引用条文正文以「无民事行为能力人 / 限制民事行为能力人」为主体要件时，
输出 `subject_mismatch:minor_article_for_adult`。**不改 status、不改 answer**，
仅在 checks 留痕，供统计误报率与后续门控决策。

默认关（`CIVIL_QA_SUBJECT_CHECK=1` 启用）。设计上宁可漏报不可误报：
只报「排他性主体冲突」，不做「可能相关」的弱判断。

覆盖边界（必须写明）：本检查抓不到 T46 类缺陷（善意施救者被定性为侵权人），
那需要「结论正确性」评估，不在本模块职责内。
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping

SWITCH_ENV = "CIVIL_QA_SUBJECT_CHECK"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: 题面「成年人受害人」信号：自称 + 成年社会角色。
#: 与理解层同一原则——按用户怎么说组织，不按法条怎么写。
_ADULT_ROLE_RE = re.compile(
    r"(家长|父母|爸爸|妈妈|丈夫|妻子|老公|老婆|员工|劳动者|职工|业主|租客|承租人|"
    r"房东|司机|行人|顾客|消费者|患者|邻居|同事|老师|本人)"
)

#: 未成年人受害信号：若这些词出现在「受伤/受害」附近，则不判定为成年人受害。
_MINOR_SUBJECT_RE = re.compile(r"(孩子|儿子|女儿|子女|未成年|小朋友|婴儿|幼儿|学生)")

#: 受害人指向自己的句式（"我搬的时候被扎带绊倒""我在小区被砸"）。
_SELF_VICTIM_RE = re.compile(r"(我被|我搬|我摔|我受|我伤|把我|我的.{0,6}(伤|骨折|损害)|我在.{0,8}被)")

#: 条文正文中的「未成年人专属主体」信号（第 1188/1199/1200/1201 条的共同要件）。
_MINOR_ARTICLE_RE = re.compile(r"(无民事行为能力人|限制民事行为能力人)")

#: 明确与成年帮工/劳务相关的条文号——出现这些时不报警（说明答案已找到正确路径）。
_ADULT_OK_ARTICLES = frozenset({1192})


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def check_subject(
    question: str,
    citations: list[dict] | list,
    article_texts: Mapping[int, str] | None = None,
) -> list[str]:
    """返回诊断项列表（空列表 = 未发现主体冲突）。

    `citations` 每项需含 `article_no`（或对象属性）；`article_texts` 为条号→正文映射，
    由调用方注入（不在本模块查库，保持纯函数便于测试）。
    缺失正文时跳过该条（不猜）。
    """
    q = question or ""
    if not q:
        return []
    # 题面主体判定：有成年角色信号、有「我」受害句式，且受害人不是未成年子女
    if not _ADULT_ROLE_RE.search(q) or not _SELF_VICTIM_RE.search(q):
        return []
    if _MINOR_SUBJECT_RE.search(q):
        # 题面同时出现未成年人（如「5 岁女儿在舞蹈班」）：受害主体是孩子，
        # 引用未成年人条文是**正确**的，直接放行（宁可漏报）。
        return []

    nums: list[int] = []
    for c in citations or []:
        no = getattr(c, "article_no", None)
        if no is None and isinstance(c, dict):
            no = c.get("article_no")
        if isinstance(no, int):
            nums.append(no)
    if not nums:
        return []
    if _ADULT_OK_ARTICLES & set(nums):
        # 答案已引成年帮工/劳务的正条，说明路径找对了，不因同时引了别条而报警
        return []

    texts = article_texts or {}
    hits: list[int] = []
    for no in nums:
        body = texts.get(no) or ""
        if body and _MINOR_ARTICLE_RE.search(body):
            hits.append(no)
    if not hits:
        return []
    return [f"subject_mismatch:minor_article_for_adult:{','.join(str(n) for n in sorted(hits))}"]
