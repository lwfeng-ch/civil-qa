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
# M5（任务 5.3）新增：结构化失败终局的 reason_code（枚举只增不改）。
# 语义：不再是统一无信息量 give_up 模板，而是可归因的失败形态分类。
CODE_REF_OVERLIMIT_UNCONVERGED = "REF_OVERLIMIT_UNCONVERGED"
CODE_ZERO_CITATION_UNCONVERGED = "ZERO_CITATION_UNCONVERGED"

#: 资源类门控 → max_iterations_reached（模型还有能力，是被预算掐断）；
#: 其它降级原因 → execution_degraded（链路/上游问题）。
RESOURCE_GATES = frozenset({"max_turns", "action_budget", "wall_time", "token_budget"})

#: 正确拒答：这类结局的答案是「该拒就拒」，合格，不许拿去当失败题改进。
CORRECT_REFUSAL_CLASSES = frozenset({INSUFFICIENT, OUT_OF_SCOPE})


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def zero_cite_switch_on(env: Mapping[str, str] | None = None) -> bool:
    """零引用早退门是否开启。**任一开关为真即开**。

    为什么必须有这个专用解析器（2026-12-09 实测，属「静默失效」）：
    引擎原先直接用 ``switch_on()``，而它只读 ``CIVIL_QA_REFUSAL_TIERS``。
    另一个常量 ``ZERO_CITE_EARLY_EXIT_ENV``（``CIVIL_QA_ZERO_CITE_EARLY_EXIT``）
    被写进 design.md / tasks.md / 实验执行清单，也被三个实验脚本显式设置，
    但代码里没有任何读取点 —— 按文档设这个变量，门不会开且不报错。
    那几个脚本之所以「看起来能用」，只是因为它们同时设了 ``CIVIL_QA_REFUSAL_TIERS``。

    语义选择「任一为真即开」而非「改读新变量」，是为了**向后兼容**：
    既有的、只设 ``CIVIL_QA_REFUSAL_TIERS`` 的跑批行为逐位不变，
    而文档里那条路径开始真正生效。两个变量同时设置时结果与只设其一相同。

    注意口径：``CIVIL_QA_REFUSAL_TIERS`` 是**一个开关管两件事**
    （结构化终局答复 + 零引用早退门），因此用旧变量开这一门时，
    相关 A/B 严格说不是干净单变量 —— 判定报告必须写明这一点。
    """
    src = os.environ if env is None else env
    if str(src.get(ZERO_CITE_EARLY_EXIT_ENV, "")).strip().lower() in _TRUTHY:
        return True
    return switch_on(src)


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

# ---------------------------------------------------------------- M5 扩展：零引用早退 + 结构化终局

#: 零引用早退开关（默认关）。开启后 Engine 在轮次预算耗尽前判定早退。
ZERO_CITE_EARLY_EXIT_ENV = "CIVIL_QA_ZERO_CITE_EARLY_EXIT"


def zero_cite_early_exit(
    no_cite_streak: int,
    repeated_answers: int,
    no_new_evidence_rounds: int,
    *,
    threshold: int = 3,
) -> bool:
    """零引用早退判定（spec 5.5.1 规则 7，纯函数、三要素与门）。

    触发 = 连续 no_citation 打回 ≥ threshold（默认 3，取 verify_max_retries
    同值口径，避免第二套阈值）∧ 重复应答 ≥ 2（零响应证据）∧ 无新增证据轮 ≥ 1
    （无收敛迹象）。任一要素缺失即不触发——宁可让 verify_max_retries 兜底，
    不误伤可恢复题（风险 #7 缓解）。
    计数全部来自 LoopState（单一事实源，Engine 注入）。
    """
    return (
        no_cite_streak >= threshold
        and repeated_answers >= 2
        and no_new_evidence_rounds >= 1
    )


def structured_failure_answer(
    reason_code: str,
    evidence_ids: list[str],
    *,
    detail: str = "",
) -> str:
    """结构化失败终局（任务 5.3）：失败原因分类 + 已检索条文清单。

    与统一无信息量 give_up 模板的区别：终局答案**可归因**
    （reason_code 机器可聚合）且**可核对**（列出系统实际检索到的条文，
    用户可自行查证「系统不是没查，是查了但没能收敛出合格答案」）。
    构造器确定性、逐行可解释；正文仍带免责声明（拒答纪律不变）。
    """
    reasons = {
        CODE_REF_OVERLIMIT_UNCONVERGED: (
            "本次回答多次尝试后仍未能把引用数量收敛到验收上限之内"
            "（逐要素作答与引用预算存在结构性张力）"
        ),
        CODE_ZERO_CITATION_UNCONVERGED: (
            "本次回答在多次打回后仍未补上可核验的条文引用，且模型对反馈无有效响应"
        ),
    }
    why = reasons.get(reason_code, detail or "验收未通过")
    listing = ""
    if evidence_ids:
        shown = evidence_ids[:12]
        listing = "\n\n系统本轮实际检索到的条文（供核对）：\n" + "\n".join(
            f"- {eid}" for eid in shown
        ) + (f"\n（共 {len(evidence_ids)} 条，仅展示前 {len(shown)} 条）"
             if len(evidence_ids) > len(shown) else "")
    return (
        "抱歉，本次回答未能通过引用核验，为避免给出无法核实依据的法律结论，"
        f"本系统暂不作答。\n\n失败原因分类：{reason_code} —— {why}。"
        f"{listing}\n\n你可以补充更具体的事实（时间、金额、合同约定等）后重试。"
    )
