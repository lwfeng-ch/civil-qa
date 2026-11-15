# -*- coding: utf-8 -*-
"""错误驱动修复：把「打回」从无差别重试改成按缺陷分流。

现状（改动前）：engine 把 `verdict.feedback` 原文回注，模型下一轮重写，缺陷类型不参与决策，
于是「缺证据」和「结论含糊」得到同一句反馈、同一个动作，重复提交还会白烧 token。

本模块给出唯一映射表 `DISPATCH`（缺陷 → 动作 + 是否需要新证据），并记录每一轮的
「触发原因 / 动作 / 输入变化 / 结果」，供逐题复盘与论文取材。

两条工程纪律：

1. **只有需要新证据才重新检索**。`missing_evidence` 与 `wrong_applicability` 才允许再检索；
   其余缺陷明确在同一批证据上改答案，避免「反复检索换汤不换药」。
2. **重复检测按缺陷签名**：同一组缺陷第二次出现，说明这一轮修复没有改变输入/输出，
   继续重试只是烧 token，交给引擎原有的收口路径（retry_exhausted / gate）。

默认关闭（`CIVIL_QA_GEN_DISCIPLINE` 控制引擎是否启用本模块）。
"""
from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from . import discipline

MAX_REPAIRS_ENV = "CIVIL_QA_REPAIR_MAX"
DEFAULT_MAX_REPAIRS = 2

ACTION_RETRIEVE_MORE = "retrieve_more"
ACTION_RETRIEVE_CONSTRAINED = "re_retrieve_with_constraints"
ACTION_SUPPLEMENT = "supplement_answer"
ACTION_REGENERATE_CONCLUSION = "regenerate_conclusion"
ACTION_FIX_CITATION = "fix_citation_map"
ACTION_TRIM_REFS = "trim_refs"
ACTION_REFUSE = "refuse_by_policy"

ACTIONS = (
    ACTION_RETRIEVE_MORE,
    ACTION_RETRIEVE_CONSTRAINED,
    ACTION_SUPPLEMENT,
    ACTION_REGENERATE_CONCLUSION,
    ACTION_FIX_CITATION,
    ACTION_TRIM_REFS,
    ACTION_REFUSE,
)


@dataclass(frozen=True)
class Dispatch:
    defect: str
    action: str
    needs_new_evidence: bool


#: 唯一映射表。新增缺陷必须同时在这里登记，`tests/test_loop_repair.py` 会校验完备性。
DISPATCH: dict[str, Dispatch] = {
    discipline.DEFECT_MISSING_EVIDENCE: Dispatch(
        discipline.DEFECT_MISSING_EVIDENCE, ACTION_RETRIEVE_MORE, True
    ),
    discipline.DEFECT_WRONG_APPLICABILITY: Dispatch(
        discipline.DEFECT_WRONG_APPLICABILITY, ACTION_RETRIEVE_CONSTRAINED, True
    ),
    discipline.DEFECT_MISSING_POINTS: Dispatch(
        discipline.DEFECT_MISSING_POINTS, ACTION_SUPPLEMENT, False
    ),
    discipline.DEFECT_VAGUE_CONCLUSION: Dispatch(
        discipline.DEFECT_VAGUE_CONCLUSION, ACTION_REGENERATE_CONCLUSION, False
    ),
    discipline.DEFECT_CITATION_MISMATCH: Dispatch(
        discipline.DEFECT_CITATION_MISMATCH, ACTION_FIX_CITATION, False
    ),
    discipline.DEFECT_TOO_MANY_REFS: Dispatch(
        discipline.DEFECT_TOO_MANY_REFS, ACTION_TRIM_REFS, False
    ),
    discipline.DEFECT_OUT_OF_SCOPE: Dispatch(
        discipline.DEFECT_OUT_OF_SCOPE, ACTION_REFUSE, False
    ),
}

DEFECT_LABELS = {
    discipline.DEFECT_MISSING_EVIDENCE: "缺证据",
    discipline.DEFECT_WRONG_APPLICABILITY: "条文适用性可疑",
    discipline.DEFECT_MISSING_POINTS: "缺题面要点",
    discipline.DEFECT_VAGUE_CONCLUSION: "结论含糊",
    discipline.DEFECT_CITATION_MISMATCH: "引用与论断不匹配",
    discipline.DEFECT_TOO_MANY_REFS: "引用超限",
    discipline.DEFECT_OUT_OF_SCOPE: "超出范围",
}

#: verify 的 checks → 缺陷。`no_citation` / `no_answer_claim` 的归因取决于证据池大小：
#: 池为空才是「缺证据」（值得再检索），池非空则是「有证据却没引/却拒答」，只需改答案。
CHECK_TO_DEFECT = {
    "no_citation": discipline.DEFECT_CITATION_MISMATCH,
    "empty_answer": discipline.DEFECT_MISSING_POINTS,
    "no_answer_claim": discipline.DEFECT_MISSING_POINTS,
    "anchor_blocking": discipline.DEFECT_CITATION_MISMATCH,
    "number_anchor_failed": discipline.DEFECT_CITATION_MISMATCH,
}

_EVIDENCE_DEPENDENT = frozenset({"no_citation", "no_answer_claim"})


def max_repairs_from_env(env: Mapping[str, str] | None = None) -> int:
    """最大修复次数。默认 2：与 `verify_max_retries` 同量级，避免变成无限重试。"""
    src = os.environ if env is None else env
    raw = str(src.get(MAX_REPAIRS_ENV, "")).strip()
    if not raw:
        return DEFAULT_MAX_REPAIRS
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_MAX_REPAIRS


def classify_from_checks(checks: Iterable[str] | None, evidence_count: int = 0) -> tuple[str, ...]:
    """把 verify 的 checks 归约成缺陷集合（去重保序）。"""
    out: list[str] = []
    for c in checks or ():
        s = str(c)
        key = s.split(":", 1)[0]
        if key == "too_many_refs":
            defect = discipline.DEFECT_TOO_MANY_REFS
        elif key == "dangling_stripped":
            defect = discipline.DEFECT_CITATION_MISMATCH
        elif key in CHECK_TO_DEFECT:
            defect = CHECK_TO_DEFECT[key]
            if key in _EVIDENCE_DEPENDENT and evidence_count <= 0:
                defect = discipline.DEFECT_MISSING_EVIDENCE
        else:
            continue
        if defect not in out:
            out.append(defect)
    return tuple(out)


def _feedback(
    defects: tuple[str, ...],
    coverage,
    frame,
    needs_new_evidence: bool,
) -> str:
    """定向补答反馈。措辞明确「不是让你拒答」——这是本模块的第一条纪律。"""
    lines = [
        "［修复指令］上一轮答案被发现以下缺陷，请**定向修复**，不要整体拒答："
    ]
    for d in defects:
        lines.append(f"- {DEFECT_LABELS.get(d, d)}（{d}）")
    if coverage is not None and getattr(coverage, "missing", ()):
        lines.append("缺失的核心要点：" + "；".join(list(coverage.missing)[:5]))
    if frame is not None and getattr(frame, "unknown_facts", ()):
        lines.append(
            "题面未明确、但结论依赖的事实："
            + "；".join(list(frame.unknown_facts)[:3])
            + "。请点名这些事实及其对结论的影响，而不是用「视情况而定」一句收尾。"
        )
    if needs_new_evidence:
        lines.append("本轮允许再执行一次检索（submit_plan 或 search_knowledge）以补充证据。")
    else:
        lines.append("本轮**不需要检索**：现有证据已足够，请直接修改答案后重新提交。")
    lines.append("答案结构依次为：明确结论 → 法律依据 → 适用分析 → 责任后果 → 例外与限制。")
    lines.append("被问的法律定性必须正面回答；已有证据支持时，不得以「取决于…」作为结论。")
    return "\n".join(lines)


@dataclass(frozen=True)
class RepairPlan:
    defects: tuple[str, ...]
    actions: tuple[str, ...]
    needs_new_evidence: bool
    feedback: str = ""
    repeated: bool = False

    def to_dict(self) -> dict:
        return {
            "defects": list(self.defects),
            "actions": list(self.actions),
            "needs_new_evidence": self.needs_new_evidence,
            "repeated": self.repeated,
            "feedback_chars": len(self.feedback),
        }


@dataclass
class RepairRecord:
    """一轮修复的完整证据：触发原因 / 动作 / 输入变化 / 结果。"""

    repair_round: int
    defects: tuple[str, ...]
    actions: tuple[str, ...]
    needs_new_evidence: bool
    input_change: str = "message_appended"
    outcome: str = "pending"
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "repair_round": self.repair_round,
            "defects": list(self.defects),
            "actions": list(self.actions),
            "needs_new_evidence": self.needs_new_evidence,
            "input_change": self.input_change,
            "outcome": self.outcome,
            "notes": list(self.notes),
        }


class RepairTracker:
    """一次运行内的修复调度器：限次、重复检测、结果回填。"""

    def __init__(self, max_repairs: int = DEFAULT_MAX_REPAIRS) -> None:
        self.max_repairs = max(0, int(max_repairs))
        self._round = 0
        self._seen: dict[tuple[str, ...], int] = {}
        self.records: list[RepairRecord] = []
        self._pending: RepairRecord | None = None

    def note_outcome(self, defects: Iterable[str] | None) -> str:
        """把上一轮修复的实际结果写回记录：resolved / unchanged / changed_but_unresolved。"""
        if self._pending is None:
            return ""
        sig = tuple(sorted({str(d) for d in (defects or ())}))
        if not sig:
            self._pending.outcome = "resolved"
        elif sig == self._pending.defects:
            self._pending.outcome = "unchanged"
        else:
            self._pending.outcome = "changed_but_unresolved"
        self._pending = None
        return self.records[-1].outcome if self.records else ""

    def plan(
        self,
        defects: Iterable[str] | None,
        coverage=None,
        frame=None,
    ) -> RepairPlan | None:
        """给出这一轮的修复计划；`None` 表示不该再修复（交给引擎原有出口）。"""
        sig = tuple(sorted({str(d) for d in (defects or ())}))
        if not sig:
            return None
        seen = self._seen.get(sig, 0)
        self._seen[sig] = seen + 1
        if seen >= 1:
            return RepairPlan(sig, (), False, "", repeated=True)
        if self._round >= self.max_repairs:
            return None

        actions = tuple(DISPATCH[d].action for d in sig if d in DISPATCH)
        needs = any(DISPATCH[d].needs_new_evidence for d in sig if d in DISPATCH)
        self._round += 1
        rec = RepairRecord(
            repair_round=self._round,
            defects=sig,
            actions=actions,
            needs_new_evidence=needs,
            input_change="user_feedback_appended" + ("+retrieval_allowed" if needs else ""),
        )
        self.records.append(rec)
        self._pending = rec
        return RepairPlan(sig, actions, needs, _feedback(sig, coverage, frame, needs))
