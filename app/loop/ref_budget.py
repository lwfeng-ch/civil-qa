# -*- coding: utf-8 -*-
"""引用预算事件聚合器（M5b）：把每题 trace 中散落的预算信号串成时序序列。

为什么需要聚合
--------------
T35/T61/T67（引用超限卡死）与 T44/T48（零引用塌缩）的失败过程散落在
trace 的多个事件里（verify 的 too_many_refs、ref_trim、repair_plan、
终局形态）。不聚合的话：
- 评测报告只能看到最终 status，看不到「第 N 轮冲突、下发指引、第 M 轮收敛/终局」
  的过程（spec 6.5.2 的取证要求）；
- 失败归因无法按「冲突形态」分层统计（冲突触发 → 削减指引下发 → 重试 → 终局）。

纪律：
- **只读聚合**：不修改任何 row / trace（跑批后一次性扫描）；
- **向后兼容**：历史 trace（事件缺失）产出空序列，不报错；
- 单一事实源：事件语义与 Tracer 写入口径一一对应，不做二次推断。
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

RefBudgetKind = Literal["conflict", "guidance", "trim", "retry", "final"]


@dataclass(frozen=True)
class RefBudgetEvent:
    """一条引用预算事件（时序序列的原子单元）。"""

    case_id: str
    turn: int
    kind: RefBudgetKind
    payload: dict

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "turn": self.turn,
            "kind": self.kind,
            "payload": self.payload,
        }


def _case_id_of(rec: dict) -> str:
    return str(rec.get("session") or rec.get("case_id") or "")


def _turn_of(rec: dict) -> int:
    t = rec.get("turn")
    if isinstance(t, int):
        return t
    a = rec.get("attempt")
    if isinstance(a, int):
        return a
    return 0


def collect_ref_budget_events(trace_events: Iterable[dict]) -> list[RefBudgetEvent]:
    """把单题（或整批）trace 事件流串成 ref_budget 时序序列。

    事件映射（只读，不修改任何输入）：
    - verify.checks 含 `too_many_refs:N` → conflict（payload：attempt / 条数）
      ——同一事件的打回 feedback 即削减指引的下发证据；
    - repair_plan（defects 含 over_cite）→ guidance（错误驱动修复指令）；
    - ref_trim → trim（确定性裁剪）；
    - 后续 verify（attempt > 冲突 attempt）→ retry（重试轮的判定结果）；
    - verify.status == pass / gate_triggered（终局类）→ final（收敛 / 终局形态）。
    历史 trace（事件缺失）→ 空序列（向后兼容，不报错）。
    """
    out: list[RefBudgetEvent] = []
    records = list(trace_events or [])
    conflict_attempts: set[int] = set()
    finished = False

    for rec in records:
        name = str(rec.get("event") or rec.get("name") or "")
        if not name or finished:
            continue
        case_id = _case_id_of(rec)
        turn = _turn_of(rec)

        if name == "verify":
            checks = [str(c) for c in (rec.get("checks") or [])]
            status = str(rec.get("status") or "")
            attempt = rec.get("attempt") if isinstance(rec.get("attempt"), int) else turn
            over = next((c for c in checks if c.startswith("too_many_refs")), None)
            if over is not None:
                conflict_attempts.add(attempt)
                n = over.split(":", 1)[1] if ":" in over else ""
                out.append(RefBudgetEvent(
                    case_id=case_id, turn=turn, kind="conflict",
                    payload={"attempt": attempt, "refs": n, "checks": checks[:6]},
                ))
                continue
            if conflict_attempts:
                # 冲突后的重试判定：收敛（pass）或再次打回
                out.append(RefBudgetEvent(
                    case_id=case_id, turn=turn, kind="retry",
                    payload={"attempt": attempt, "status": status},
                ))
            if status == "pass":
                out.append(RefBudgetEvent(
                    case_id=case_id, turn=turn, kind="final",
                    payload={"form": "converged"},
                ))
                finished = True
            continue

        if name == "repair_plan":
            defects = [str(d) for d in (rec.get("defects") or [])]
            if any("over" in d or "cite" in d or "ref" in d for d in defects):
                out.append(RefBudgetEvent(
                    case_id=case_id, turn=turn, kind="guidance",
                    payload={"defects": defects[:8]},
                ))
            continue

        if name == "ref_trim":
            out.append(RefBudgetEvent(
                case_id=case_id, turn=turn, kind="trim",
                payload=dict(rec.get("payload") or {k: v for k, v in rec.items()
                            if k not in ("event", "session", "turn")} ),
            ))
            continue

        if name == "gate_triggered":
            gate = str(rec.get("gate") or "")
            if gate in ("retry_exhausted", "repeated_answer", "zero_cite_early_exit"):
                out.append(RefBudgetEvent(
                    case_id=case_id, turn=turn, kind="final",
                    payload={"form": gate, "reason": str(rec.get("reason") or "")[:120]},
                ))
                finished = True
            continue

    return out