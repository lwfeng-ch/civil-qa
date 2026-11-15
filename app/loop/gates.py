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
    # 已执行过的查询（归一化后）。用来区分两种「再查一次」：
    #   - 换个说法问同一件事 → 应拒绝（重复动作不会带来新证据）
    #   - 真的换了个新查询     → 必须放行（这是多轮检索的正当代价，也是本架构的价值所在）
    # 只按字符串归一判断，不看结果集：后者会把「新查询恰好命中同一批条文」误判成重复，
    # 而那恰恰是检索层正常工作时的样子。
    searched_queries: list[str] = field(default_factory=list)
    # 连续「空决策」轮数：模型返回了合法决策，但既不检索、也不交卷。
    #
    # 为什么必须单独计数：`fingerprints` 只在**真正执行检索后**追加（见 engine._search），
    # 所以「连续 8 轮返回 submit_plan 之外的无效动作」时指纹长度不变，
    # `doom_repeats` 的 `len(fingerprints) < need` 判定恒为 False —— 门控看不见空转。
    # 实测 24 题评测里有 5 题（T35/T38/T57/T63/T95）就是这样烧光 action_budget 与 max_turns，
    # 单题 3.3–3.9 万 token，是正常题的 4–5 倍，且最终产出为 0。
    idle_rounds: int = 0
    # 模型调用失败次数（网络/端点/协议传输层），与 `idle_rounds` 分开计数。
    #
    # 为什么分开：`driver` 在 API 调用失败时返回 `valid=False`，形态与「模型写了非法 JSON」
    # 相同，但责任方完全不同 —— 前者是系统/网络，后者是模型。
    # 若不分开，一次网络抖动连坏 3 次会被 `idle_loop` 判成「模型空转」而降级，
    # 实测 v3 里 6 道题就是这样被误判（3-5 次 SSL EOF → idle_loop）。
    call_failures: int = 0
    # 验收重试期间「答案与上次逐字相同」的连续次数。
    # 实测 T07 连续 4 次交同一句 8 字结论、烧掉 42,835 token 后被 retry_exhausted 判死；
    # 若在第 2 次就能识别，可直接省下约 3 万 token（全量同类形态约 19 万 token）。
    repeated_answers: int = 0
    last_answer: str = ""
    # 连续「非法 JSON 决策」次数。
    #
    # 为什么单独计：2026-11-07 全量实测 178 次决策解析失败（Expecting ',' delimiter 143 次、
    # Extra data 35 次），且同一 session 连续 3 次报**完全相同的 column 值**——
    # 说明这是确定性行为而非随机抖动：模型对特定输入上下文稳定输出畸形 JSON。
    #
    # 这些题的 `search=0` 曾被误读成「模型不检索」，实际是「模型没产出任何有效决策」，
    # 于是被 `idle_loop` 判死——归因错层（编排层背了协议层的锅）。
    # 本字段让归因落回协议层：连续 2 次非法即 `protocol_failure` 降级。
    invalid_decisions: int = 0
    # 连续「传输层失败」轮数（HTTP 429/5xx、超时、连接重置）。
    #
    # 为什么必须与 `invalid_decisions` 分开（2026-11-15 实测）：两者性质不同——
    #   - `invalid_decisions`：模型写出了非法 JSON，是协议遵从问题，纠偏有效
    #   - `transport_failures`：端点数次限流/网络故障，模型根本没被问到，纠偏无效
    # 全量 100 题实测：JSON 模式窗口内 59 次非法决策中 58 次是 429、0 次语法错误，
    # 却仍产生 10 次 `protocol_failure` 把题判死——归因完全落错层。
    # 分开计数后可给传输失败更宽的阈值（3 次，含退避），且归因落 `transport_failure`，
    # 不再污染「协议遵从」这个指标。
    transport_failures: int = 0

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
        # 空转门控：连续若干轮既没检索也没交卷。放在最后，避免抢在更有解释力的门控前面。
        #
        # 阈值必须 ≥3，且不小于 `no_progress_rounds`。原因是「零新增后反复请求检索」这条路径
        # 要连拒两次（`rejected_actions > 2`）才会走 `_force_answer` 强制作答 ——
        # 那一步比直接降级更有价值（能保住已检索到的条文与作答机会）。
        # 若 idle 阈值取 2，空转门控会在第 2 轮抢先触发，把 `_force_answer` 的补救路径整个吃掉，
        # 实测表现为 `test_loop_is_gated` 与实际会话都变成 idle_loop 降级。
        idle_limit = max(3, c.no_progress_rounds + 1)
        if state.idle_rounds >= idle_limit:
            return GateResult(
                True, "idle_loop", f"连续 {state.idle_rounds} 轮既未检索也未交卷"
            )
        return GateResult.open()

    def _doomed(self, state: LoopState) -> bool:
        need = self.cfg.doom_repeats + 1
        if len(state.fingerprints) < need:
            return False
        tail = list(state.fingerprints)[-need:]
        return len(set(tail)) == 1
