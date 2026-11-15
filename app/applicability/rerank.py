"""适用性 → 检索后候选的**重排信号**（默认关闭）。

三条不许越界（与 ``app/loop/citation.py`` 的补引纪律同一形态）：

1. **只重排，不删除**：``apply_rerank`` 返回的候选集合与输入完全相同（长度、
   元素、顺序之外的属性都不变），只是顺序可能改变。证据不足（``信息不足``）
   与「可能相关」都会保留——删掉一个候选等于系统替模型做了一次它没做的排除。
2. **默认关**：``CIVIL_QA_APPLICABILITY`` 未设真值时 ``switch_on()`` 为假，
   ``apply_rerank`` 首支直接返回输入副本，行为逐位等于改动前。
3. **异常不放大**：单条条文判定抛错时按「信息不足」对待（不降权），
   不能让一条脏数据把整批候选顺序掀翻。
"""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence

from .facts import extract_facts
from .matcher import evaluate
from .schema import AnnotationRecord, ApplicabilityLevel, ApplicabilityResult

#: 显式开关。默认关闭：关闭时本模块不产生任何重排行为。
SWITCH_ENV = "CIVIL_QA_APPLICABILITY"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: 档位→权重。权重只决定顺序，不决定取舍；同权重保持原检索顺序（稳定排序）。
ORDER: dict[ApplicabilityLevel, int] = {
    ApplicabilityLevel.DIRECT: 0,
    ApplicabilityLevel.SUPPORTING: 1,
    ApplicabilityLevel.POSSIBLE: 2,
    ApplicabilityLevel.INSUFFICIENT: 3,
    ApplicabilityLevel.NOT_APPLICABLE: 4,
}


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    """开关是否打开。默认关闭，且只认显式真值字符串。"""
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def evaluate_candidates(
    question: str,
    candidates: Sequence[tuple[str, str]],
    annotations: Mapping[str, AnnotationRecord] | None = None,
) -> list[ApplicabilityResult]:
    """对候选逐条判定。单条异常降级为「信息不足」，不污染同批其它候选。"""
    facts = extract_facts(question)
    ann = annotations or {}
    out: list[ApplicabilityResult] = []
    for cid, text in candidates:
        try:
            out.append(evaluate(cid, text, facts, ann.get(cid)))
        except Exception:  # noqa: BLE001 单条判定失败不得让整批重排崩掉
            out.append(
                ApplicabilityResult(
                    article_id=cid,
                    applicability=ApplicabilityLevel.INSUFFICIENT,
                    reason="适用性判定异常，按信息不足处理（不降权）",
                )
            )
    return out


def rank_signal(results: Sequence[ApplicabilityResult]) -> dict[str, int]:
    """id → 权重。权重越小越靠前。"""
    return {r.article_id: ORDER[r.applicability] for r in results}


def apply_rerank(
    question: str,
    candidates: Sequence[tuple[str, str]],
    annotations: Mapping[str, AnnotationRecord] | None = None,
    enabled: bool | None = None,
) -> list[tuple[str, str]]:
    """返回重排后的候选列表。**长度与元素集合不变**，只可能改顺序。

    关闭时返回 ``list(candidates)``：内容与顺序逐位等于输入。
    """
    on = switch_on() if enabled is None else bool(enabled)
    if not on:
        return list(candidates)
    results = evaluate_candidates(question, candidates, annotations)
    key = rank_signal(results)
    fallback = len(ORDER)
    return sorted(candidates, key=lambda c: key.get(c[0], fallback))
