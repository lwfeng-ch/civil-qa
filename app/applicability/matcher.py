"""条文适用性判定：确定性规则优先，事实不明一律 unknown。

为什么「不适用」的门槛抬得这么高：``NOT_APPLICABLE`` 只作为重排的降权信号
使用（``rerank.apply_rerank`` 只调整顺序、不删除候选）。一旦允许「条件没对上」
就推出「不适用」，任何题面表述差异都会把正确条文降权——错误会从「引错条文」
变成「排序丢失」，那是更难发现的失败。故本模块只承认两类硬冲突，且都可逐字核对：

  1. 条文正文**唯一**限定的行为能力档位与题面年龄定档相斥；
  2. 题面主体命中**人工核验过**的排除项（``AnnotationRecord.excluded_subjects``）。

其余一律落在 matched / unknown 两栏。``unmatched_conditions`` 只装「已证否」的
条件，与 ``conflicts`` 一一对应——不拿它当「题面没提到」的垃圾桶。

本模块不调用任何模型：LLM 在本设计里只被允许做题面事实抽取，而这一步同样是
纯正则实现（见 ``facts.extract_facts``），因为判定必须可复现。
"""
from __future__ import annotations

from .conditions import (
    capacity_terms_in,
    conditions_of_text,
    element_terms_in,
    is_reference_article,
)
from .facts import Facts
from .schema import AnnotationRecord, ApplicabilityLevel, ApplicabilityResult


def evaluate(
    article_id: str,
    text: str,
    facts: Facts,
    annotation: AnnotationRecord | None = None,
) -> ApplicabilityResult:
    """对单条条文给出适用性判定。

    ``annotation`` 只接受**已人工核验**的记录（``schema.load_annotations`` 已保证
    这点）；未经核验的候选标注不会走到这里。
    """
    body = text or ""
    matched: list[str] = []
    unmatched: list[str] = []
    unknown: list[str] = []
    conflicts: list[str] = []
    evidence: list[str] = []

    if annotation is not None:
        required = list(annotation.required_subjects) + list(annotation.required_scenes)
        caps: tuple[str, ...] = ()
        excluded = list(annotation.excluded_subjects)
        evidence.append(f"条件来源：人工核验标注（verified_by={annotation.verified_by}）")
    else:
        required = sorted(conditions_of_text(body))
        caps = capacity_terms_in(body)
        excluded = []

    for term in excluded:
        if term in facts.subjects or term in facts.scenes:
            unmatched.append(term)
            conflicts.append(f"题面主体「{term}」命中人工核验的排除项")

    if caps:
        if len(caps) > 1:
            # 多档并列（如第1201条同时写「无民事行为能力人或者限制民事行为能力人」）
            # 时，单凭条文无法把主体钉到某一档：这是 unknown，不是冲突。
            unknown.append(
                "条文正文同时出现多个行为能力档位（"
                + "、".join(caps)
                + "），单凭条文无法唯一确定主体"
            )
        else:
            term = caps[0]
            if facts.capacity is None:
                unknown.append(f"条文限定主体为「{term}」，题面未给出足以定档的年龄")
            elif facts.capacity == term:
                matched.append(term)
                evidence.append(f"条文原文含「{term}」；题面年龄定档为「{facts.capacity}」")
            else:
                unmatched.append(term)
                conflicts.append(
                    f"条文限定「{term}」，题面年龄定档为「{facts.capacity}」，档位相斥"
                )
                evidence.append(f"条文原文含「{term}」；题面年龄定档为「{facts.capacity}」")

    for term in required:
        if term in facts.subjects or term in facts.scenes:
            matched.append(term)
            evidence.append(f"条文原文含「{term}」；题面亦出现「{term}」")
        else:
            unknown.append(f"条文含条件「{term}」，题面未提及，无法确认")

    for term in element_terms_in(body):
        if term in facts.elements:
            matched.append(term)
            evidence.append(f"条文以「{term}」为要件；题面出现「{term}」")
        else:
            unknown.append(f"条文以「{term}」为构成要件，题面未指明该事实")

    if conflicts:
        level = ApplicabilityLevel.NOT_APPLICABLE
        reason = "硬冲突：" + "；".join(conflicts)
    elif not (caps or required or element_terms_in(body)):
        level = ApplicabilityLevel.INSUFFICIENT
        reason = "条文正文未含可判定的主体/场景/要件条件，无法据条文本身判定适用性"
    elif matched and not unknown:
        if annotation is None and is_reference_article(body):
            level = ApplicabilityLevel.SUPPORTING
            reason = "可判条件全部命中，但该条为指引性条文，只把适用引向别处"
        else:
            level = ApplicabilityLevel.DIRECT
            reason = "可判条件全部命中：" + "、".join(matched)
    elif matched:
        level = ApplicabilityLevel.POSSIBLE
        reason = "部分条件命中，仍有关键条件未明：" + "；".join(unknown)
    else:
        level = ApplicabilityLevel.INSUFFICIENT
        reason = "已识别条件在题面均未出现，其余条件不明：" + "；".join(unknown)

    evidence.append("条文正文片段：" + body[:80].replace("\n", " "))
    return ApplicabilityResult(
        article_id=article_id,
        applicability=level,
        matched_conditions=tuple(_dedupe(matched)),
        unmatched_conditions=tuple(_dedupe(unmatched)),
        unknown_conditions=tuple(_dedupe(unknown)),
        conflicts=tuple(_dedupe(conflicts)),
        evidence=tuple(_dedupe(evidence)),
        reason=reason,
    )


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for x in items:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out
