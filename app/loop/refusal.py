# -*- coding: utf-8 -*-
"""分级拒答：把 4 个流程状态映射为 7 个答案等级 + 机器可读 reason code。

为什么需要它（交接文档 §3.6.1 / §9 坑 12）：`status` 是**流程**结局，`ok` 是**答案**是否
合格，两者是两套判据。把 `status != passed` 当成「答错」，会把正确拒答（超范围、检索后确无
依据）误列成失败题——上一轮就这样误读了 T78（`ok=True` 的正确拒答）。

本模块只做一件事：给定 `status / checks / gate`，给出

- `answer_class`：answerable / partially_answerable / insufficient_evidence /
  out_of_scope / verification_failed / execution_degraded / max_iterations_reached
- `reason_code`：机器可读、稳定、可聚合（全大写，写进轨迹与结果 json）
- `is_correct_refusal`：**正确拒答视为合格结果**，不许当缺陷去「修」

默认关闭（`CIVIL_QA_REFUSAL_TIERS`）。关闭时引擎不写这两个字段，
`RunResult.to_dict()` 与改动前逐位相同（守卫见 `tests/test_loop_refusal.py`）。
"""
from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

SWITCH_ENV = "CIVIL_QA_REFUSAL_TIERS"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

ANSWERABLE = "answerable"
PARTIALLY = "partially_answerable"
INSUFFICIENT = "insufficient_evidence"
OUT_OF_SCOPE = "out_of_scope"
VERIFICATION_FAILED = "verification_failed"
EXECUTION_DEGRADED = "execution_degraded"
MAX_ITERATIONS = "max_iterations_reached"

ANSWER_CLASSES = (
    ANSWERABLE,
    PARTIALLY,
    INSUFFICIENT,
    OUT_OF_SCOPE,
    VERIFICATION_FAILED,
    EXECUTION_DEGRADED,
    MAX_ITERATIONS,
)

CODE_ANSWER_OK = "ANSWER_OK"
CODE_ANSWER_PARTIAL = "ANSWER_PARTIAL_COVERAGE"
CODE_EMPTY_EVIDENCE = "NO_EVIDENCE_AFTER_SEARCH"
CODE_VERIFY_EXHAUSTED = "VERIFY_RETRY_EXHAUSTED"
CODE_ANSWER_UNCHANGED = "ANSWER_UNCHANGED_REPEAT"
CODE_VERIFY_FAILED = "CITATION_VERIFICATION_FAILED"
CODE_SCOPE = "SCOPE_OUT_OF_RANGE"
CODE_TRANSPORT = "UPSTREAM_TRANSPORT_DEGRADED"
CODE_PROTOCOL = "MODEL_PROTOCOL_DEGRADED"
CODE_RESOURCE = "RESOURCE_LIMIT_REACHED"

#: 资源类门控 → max_iterations_reached（模型还有能力，是被预算掐断）；
#: 其它降级原因 → execution_degraded（链路/上游问题）。
RESOURCE_GATES = frozenset({"max_turns", "action_budget", "wall_time", "token_budget"})

#: 正确拒答：这类结局的答案是「该拒就拒」，合格，不许拿去当失败题改进。
CORRECT_REFUSAL_CLASSES = frozenset({INSUFFICIENT, OUT_OF_SCOPE})


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


@dataclass(frozen=True)
class RefusalInfo:
    answer_class: str
    reason_code: str
    detail: str = ""
    is_correct_refusal: bool = False

    def to_dict(self) -> dict:
        return {
            "answer_class": self.answer_class,
            "reason_code": self.reason_code,
            "detail": self.detail,
            "is_correct_refusal": self.is_correct_refusal,
        }

    def log_line(self) -> str:
        return (
            f"answer_class={self.answer_class} reason_code={self.reason_code} "
            f"correct_refusal={int(self.is_correct_refusal)} detail={self.detail}"
        )


def classify(
    status: str,
    checks: Iterable[str] | None = None,
    gate: str = "",
    coverage: dict | None = None,
) -> RefusalInfo:
    """把一次运行的结局归类。纯函数：同样的输入永远同样的输出。"""
    cs = [str(c) for c in (checks or ())]
    st = str(status or "")

    if st == "blocked":
        scope = ""
        for c in cs:
            if c.startswith("scope:"):
                scope = c.split(":", 1)[1]
                break
        return RefusalInfo(OUT_OF_SCOPE, CODE_SCOPE, scope or "前置范围守卫", True)

    if st == "passed":
        partial = bool(coverage) and str(coverage.get("status")) == "partially_covered"
        if partial:
            return RefusalInfo(PARTIALLY, CODE_ANSWER_PARTIAL, "部分要点未覆盖")
        return RefusalInfo(ANSWERABLE, CODE_ANSWER_OK)

    if st == "give_up":
        if "legitimate_refusal" in cs:
            return RefusalInfo(INSUFFICIENT, CODE_EMPTY_EVIDENCE, "检索后确无直接依据", True)
        if "repeated_answer" in cs:
            return RefusalInfo(
                VERIFICATION_FAILED, CODE_ANSWER_UNCHANGED, "重试答案逐字未变"
            )
        if "retry_exhausted" in cs:
            return RefusalInfo(
                VERIFICATION_FAILED, CODE_VERIFY_EXHAUSTED, "验收重试耗尽"
            )
        return RefusalInfo(VERIFICATION_FAILED, CODE_VERIFY_FAILED, "引用核验未通过")

    # degraded 及任何未知状态：一律按执行降级处理，但保留门控名便于聚合。
    g = str(gate or "")
    code = f"GATE_{g.upper()}" if g else CODE_RESOURCE
    if g in RESOURCE_GATES:
        return RefusalInfo(MAX_ITERATIONS, CODE_RESOURCE, g or "预算耗尽")
    if g == "transport_failure":
        return RefusalInfo(EXECUTION_DEGRADED, CODE_TRANSPORT, "传输层失败（限流/网络）")
    if g == "protocol_failure":
        return RefusalInfo(EXECUTION_DEGRADED, CODE_PROTOCOL, "模型连续输出非法协议")
    return RefusalInfo(EXECUTION_DEGRADED, code, g)


@dataclass
class RefusalLog:
    """一次运行的分级拒答记录（进 RunResult，也进轨迹）。"""

    info: RefusalInfo
    history: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        out = self.info.to_dict()
        if self.history:
            out["history"] = list(self.history)
        return out
