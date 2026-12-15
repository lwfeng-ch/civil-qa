# -*- coding: utf-8 -*-
"""数值规则影子校验器（M3b，默认关）：只诊断不门控。

背景（2026-11-24 人工质检 T06）：
- precision=1.0（引用全对）、支撑成立，但**漏算定金 20% 上限**——
  引用质量指标抓不到「数值结论错误」，这正是 C1 类缺陷；
- 中文数字三重障碍（条文写「百分之二十」、答案写「20%」、基数指代「二成」）
  使字符串比对必然漏判，必须先经 `normalize_number` 归一到同一可比数值。

纪律（spec 5.3.1 规则 7）：
- **只诊断留痕**：输出追加 checks 诊断项 `numeric_shadow:<rule_id>:<status>`
  与 trace，不改 status、不改 answer——误报会让「系统答对了」被判错，
  比漏报更难解释（与 subject_check 同形态）；
- **误报率 <2% 方可进门控评估**（本模块不提供门控）；
- 规则表数据驱动：新增规则只加 `NumericRule` 记录，不改代码；
- 仅当**答案与引用条文同时命中 trigger_terms** 才评估（否则 not_applicable），
  防止「问题提到定金但答案没写数值」这类无信息场景产生噪声。

首批规则（3 条，全部为民法典明文数值）：
1. deposit_cap_20pct：定金不得超过主合同标的额 20%（第 586 条第 2 款）
2. penalty_cap_30pct：违约金超过损失 30% 可调减参照（司法解释口径，第 585 条）
3. gift_return_3yr：赠与撤销权 1 年除斥期（第 663 条）/知道撤销事由
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from app.corpus.cn_number import normalize_number

SWITCH_ENV = "CIVIL_QA_NUMERIC_SHADOW"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: 数值提取：答案里所有「数值短语」（含中文数字、百分比、成数）。
_NUM_PHRASE_RE = re.compile(
    r"(百分之[0-9一二三四五六七八九十百千零〇两]+|[0-9]+(?:\.[0-9]+)?\s*[%％]?|"
    r"[一二三四五六七八九十百千零〇两]+\s*成|[两双一二三四五六七八九十0-9]+\s*倍)"
)


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


@dataclass(frozen=True)
class NumericRule:
    """一条数值规则（数据驱动：新增规则只加记录不改代码）。

    `kind`：
      - cap：答案数值不得超过 value（超上限 → diagnostic）
      - floor：答案数值不得低于 value（低于下限 → diagnostic）
      - ratio：答案数值应与 value 相等（±1% 容差）
    `trigger_terms`：答案与引用条文**同时**命中才评估（任一缺失 → not_applicable）。
    """

    rule_id: str
    article_id: str
    kind: Literal["cap", "floor", "ratio"]
    value: float
    trigger_terms: tuple[str, ...]
    note: str = ""


@dataclass(frozen=True)
class ShadowDiagnosis:
    """单规则诊断结果（status 三态）。

    - pass：命中规则且数值合规
    - diagnostic：命中规则且数值越限（**不是错误**，是待人工复核的诊断信号）
    - not_applicable：触发词不齐（不评估，零噪声）
    """

    rule_id: str
    status: Literal["pass", "diagnostic", "not_applicable"]
    detail: str

    def to_check(self) -> str:
        return f"numeric_shadow:{self.rule_id}:{self.status}"


#: 首批规则表（数据驱动扩展位）。
DEFAULT_RULES: tuple[NumericRule, ...] = (
    NumericRule(
        rule_id="deposit_cap_20pct",
        article_id="《民法典》#第586条",
        kind="cap",
        value=0.20,
        trigger_terms=("定金",),
        note="定金数额不得超过主合同标的额的百分之二十（第586条第2款）",
    ),
    NumericRule(
        rule_id="penalty_lift_cap_30pct",
        article_id="《最高人民法院关于适用《中华人民共和国民法典》合同编通则若干问题的解释》#第65条",
        kind="cap",
        value=0.30,
        trigger_terms=("违约金",),
        note="违约金超过造成损失的百分之三十的可参照调减（合同编通则解释第65条）",
    ),
    NumericRule(
        rule_id="revocation_1yr",
        article_id="《民法典》#第663条",
        kind="floor",
        value=1.0,
        trigger_terms=("撤销", "赠与"),
        note="赠与人撤销权自知道或应当知道撤销事由之日起一年内行使（第663条）",
    ),
)


def _hit_terms(text: str, terms: Sequence[str]) -> bool:
    return any(t in (text or "") for t in terms)


def _extract_numbers(text: str) -> list[float]:
    """提取文本中全部数值短语并归一（解析失败的短语丢弃，不猜）。"""
    out: list[float] = []
    for m in _NUM_PHRASE_RE.finditer(text or ""):
        v = normalize_number(m.group(0))
        if v is not None:
            out.append(v)
    return out


def shadow_check_numbers(
    question: str,
    answer: str,
    citations: Sequence,
    rules: Sequence[NumericRule] = DEFAULT_RULES,
) -> list[ShadowDiagnosis]:
    """数值规则影子校验（纯函数，确定性）。

    评估前提（三重命中，缺一 → not_applicable）：
    1. 答案命中 trigger_terms（模型在谈这个规则的话题）；
    2. 引用条文集（citations 的 snippet/context 合并文本）命中 trigger_terms；
    3. 答案含可归一数值。

    判定（归一数值与规则值比较，容忍中文数字三重形态差异）：
    - cap：数值 > value → diagnostic；否则 pass
    - floor：数值 < value → diagnostic；否则 pass
    - ratio：|数值 - value| / value > 0.01 → diagnostic；否则 pass
    """
    ans = answer or ""
    cite_text = " ".join(
        (getattr(c, "snippet", "") or "") + " " + (getattr(c, "context", "") or "")
        for c in (citations or [])
    )

    results: list[ShadowDiagnosis] = []
    for rule in rules:
        if not _hit_terms(ans, rule.trigger_terms):
            results.append(ShadowDiagnosis(
                rule_id=rule.rule_id, status="not_applicable",
                detail="答案未命中触发词，不评估",
            ))
            continue
        if not _hit_terms(cite_text, rule.trigger_terms):
            results.append(ShadowDiagnosis(
                rule_id=rule.rule_id, status="not_applicable",
                detail="引用条文未命中触发词，不评估（答案谈了但依据不在场）",
            ))
            continue
        nums = _extract_numbers(ans)
        if not nums:
            results.append(ShadowDiagnosis(
                rule_id=rule.rule_id, status="not_applicable",
                detail="答案无数值表述，不评估",
            ))
            continue
        # 语义方向：取「最大数值对标 cap、最小数值对标 floor」——
        # 多数值并存时保守取最接近越限的候选（宁可多诊断供人工复核）
        if rule.kind == "cap":
            worst = max(nums)
            if worst > rule.value * (1 + 1e-9):
                results.append(ShadowDiagnosis(
                    rule_id=rule.rule_id, status="diagnostic",
                    detail=f"答案数值 {worst} 超过规则上限 {rule.value}（{rule.note}）",
                ))
            else:
                results.append(ShadowDiagnosis(
                    rule_id=rule.rule_id, status="pass",
                    detail=f"答案数值 {worst} 未超上限 {rule.value}",
                ))
        elif rule.kind == "floor":
            worst = min(nums)
            if worst < rule.value * (1 - 1e-9):
                results.append(ShadowDiagnosis(
                    rule_id=rule.rule_id, status="diagnostic",
                    detail=f"答案数值 {worst} 低于规则下限 {rule.value}（{rule.note}）",
                ))
            else:
                results.append(ShadowDiagnosis(
                    rule_id=rule.rule_id, status="pass",
                    detail=f"答案数值 {worst} 未低于下限 {rule.value}",
                ))
        else:  # ratio
            matched = any(abs(v - rule.value) / rule.value <= 0.01 for v in nums)
            if matched:
                results.append(ShadowDiagnosis(
                    rule_id=rule.rule_id, status="pass",
                    detail=f"答案数值与规则值 {rule.value} 相容（±1%）",
                ))
            else:
                results.append(ShadowDiagnosis(
                    rule_id=rule.rule_id, status="diagnostic",
                    detail=f"答案数值 {nums} 与规则值 {rule.value} 不相容（{rule.note}）",
                ))
    return results