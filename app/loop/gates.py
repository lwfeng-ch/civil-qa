"""六道资源门控：每轮开头评估，首个触发者定生死。

设计原则：停机权从模型手里收回。模型可以决定「查什么」，但不能决定「查到什么时候停」。
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from ..config import LoopConfig


@dataclass
class GateResult:
    triggered: bool
    name: str = ""
    reason: str = ""

    @classmethod
    def open(cls) -> "GateResult":
        return cls(False)


@dataclass
class LoopState:
    turn: int = 0
    start_ts: float = 0.0
    tokens: int = 0
    actions: int = 0
    no_progress_rounds: int = 0
    # 被系统拒绝的检索动作计数。给「零新增后仍反复请求检索」的模型兜底：
    # 拒绝两次之后直接降级，而不是让它继续请求、把 max_turns 烧光才被拦。
    rejected_actions: int = 0
    fingerprints: deque[str] = field(default_factory=lambda: deque(maxlen=8))
    new_evidence_per_round: list[int] = field(default_factory=list)

    def elapsed(self, now: float) -> float:
        return now - self.start_ts


class GateEvaluator:
    def __init__(self, cfg: LoopConfig) -> None:
        self.cfg = cfg

    def evaluate(self, state: LoopState, now: float) -> GateResult:
        c = self.cfg
        if state.turn >= c.max_turns:
            return GateResult(True, "max_turns", f"已达轮数上限 {c.max_turns} 轮")
        elapsed = state.elapsed(now)
        if elapsed >= c.wall_time_s:
            return GateResult(True, "wall_time", f"已超墙钟上限 {c.wall_time_s:.0f}s（实际 {elapsed:.1f}s）")
        if state.tokens >= c.token_budget:
            return GateResult(True, "token_budget", f"已超 token 预算 {c.token_budget}")
        if state.actions >= c.action_budget:
            return GateResult(True, "action_budget", f"已超动作预算 {c.action_budget} 次")
        if self._doomed(state):
            return GateResult(
                True, "doom_repeats", f"连续 {c.doom_repeats + 1} 次等价动作（查询与结果集高度重合）"
            )
        if state.no_progress_rounds >= c.no_progress_rounds:
            return GateResult(True, "no_progress", f"连续 {c.no_progress_rounds} 轮检索零新增证据")
        return GateResult.open()

    def _doomed(self, state: LoopState) -> bool:
        need = self.cfg.doom_repeats + 1
        if len(state.fingerprints) < need:
            return False
        tail = list(state.fingerprints)[-need:]
        return len(set(tail)) == 1
