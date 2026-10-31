"""受控智能体循环：门控 -> 决策 -> 工具执行 -> 观察回填 -> 验收。

模型只保留「规划检索」与「提交答案」两项权力；停机、合格判定、引用可信度
全部由本模块与 verify 层以确定性代码执行。
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Config
from ..observe.context import trace as observe_trace
from ..retrieval.hybrid import Retriever
from ..retrieval.understanding import analyze
from ..verify.verdict import DISCLAIMER, Citation, Verifier, VerdictResult, is_smalltalk, out_of_scope
from .driver import Driver, Runtime, build_driver, estimate_tokens
from .evidence import Evidence, EvidencePool
from .gates import GateEvaluator, LoopState
from .protocol import assistant_message, build_system_prompt, protocol_error_message
from .trace import Tracer, trace_path_for

_ARTICLE_MENTION = re.compile(r"第\s*(?:\d+|[一二三四五六七八九十百千零〇两]+)\s*条")

SCOPE_GUIDANCE = {    "刑事法律问题": "本系统面向民事法律咨询，刑事案件涉及侦查、批捕、量刑等程序，不适合由本系统给出判断。建议立即咨询执业律师或拨打当地法律援助热线。",
    "法律文书代写": "本系统不提供法律文书代写服务，仅能就相关民事法律条文作检索与说明。建议由执业律师根据具体案情起草。",
    "诉讼策略与结果预测": "诉讼策略与裁判结果受证据、管辖、法官裁量等多重因素影响，本系统不对此作预测。建议携带材料咨询执业律师。",
}


@dataclass
class RunResult:
    status: str
    answer: str
    citations: list[Citation] = field(default_factory=list)
    rounds: int = 0
    tokens: int = 0
    elapsed_s: float = 0.0
    gate: str = ""
    gate_reason: str = ""
    attempts: int = 0
    evidence_ids: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    trace_path: str = ""
    session_id: str = ""
    trace_id: str = ""

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "answer": self.answer,
            "citations": [c.to_dict() for c in self.citations],
            "rounds": self.rounds,
            "tokens": self.tokens,
            "elapsed_s": round(self.elapsed_s, 3),
            "gate": self.gate,
            "gate_reason": self.gate_reason,
            "attempts": self.attempts,
            "evidence_ids": self.evidence_ids,
            "checks": self.checks,
            "trace_path": self.trace_path,
            "session_id": self.session_id,
            "trace_id": self.trace_id,
        }


def _fingerprint(query: str, ids: list[str]) -> str:
    """动作指纹：查询归一 + 结果集签名。

    只比对查询串会漏判——模型换个同义词，字符串不同但检索结果完全一致。
    叠加结果集签名后，「等价动作」才判得准。
    """
    norm = "".join(ch for ch in query if ch.isalnum())
    sig = hashlib.md5(("|".join(sorted(ids))).encode("utf-8")).hexdigest()[:12]
    return f"{norm}:{sig}"


def _trim(messages: list[dict], keep_pairs: int = 6, token_limit: int = 0) -> list[dict]:
    """保留 system + 最近若干轮。

    100 万 token 窗口下基本不会触发第二段；一旦触发，说明证据或历史异常膨胀，
    此时从最早的历史对开始丢，保住 system 与最后一轮用户问题。
    """
    trimmed = list(messages)
    if len(trimmed) > 2 + keep_pairs * 2:
        trimmed = [messages[0], messages[1]] + messages[-(keep_pairs * 2) :]
    if token_limit > 0:
        while len(trimmed) > 3 and estimate_tokens(trimmed) > token_limit:
            del trimmed[1:3]
    return trimmed


class Engine:
    def __init__(self, cfg: Config, retriever: Retriever | None = None, driver: Driver | None = None) -> None:
        self.cfg = cfg
        self.retriever = retriever or Retriever(cfg)
        self.driver = driver or build_driver(cfg)
        self.verifier = Verifier(self.retriever, cfg.verify)
        self.gates = GateEvaluator(cfg.loop)
        # 上下文适配：取循环预算与声明窗口的 80% 中较小者。
        # 窗口按需求设为 100 万，但预算才是真正的闸门，二者不能互相替代。
        window = int(getattr(cfg.llm, "context_window", 0) or 0)
        self.context_limit = min(cfg.loop.token_budget, int(window * 0.8)) if window else cfg.loop.token_budget

    def run(
        self,
        question: str,
        session_id: str | None = None,
        trace_dir: str | Path = "logs",
        on_event=None,
        history: list[dict] | None = None,
        trace_kind: str = "",
        trace_meta: dict | None = None,
        trace_source: str = "",
    ) -> RunResult:
        """执行一次作答，并在观测层开一条根 trace。

        观测是旁路：观测库不可用时本方法的行为与接入前完全一致，
        返回值只多一个 trace_id 字段（空串表示未记录）。

        `trace_source` 决定轨迹落到哪个文件（见 `trace_path_for`）：
        真实问答默认进 `traces.jsonl`，demo / test / eval / verify 各进独立文件。
        不区分来源会让「通过率」这类统计被重复的演示题稀释——
        历史上就有单题重复 648 次、占样本 38% 的记录。
        """
        kind = trace_kind or ("chat" if session_id else "qa")
        source = trace_source or kind
        # 全局轨迹目录可由环境变量覆盖：单元测试与离线演示用它把轨迹整体
        # 重定向到临时目录，避免污染 logs/traces.jsonl（那是真实运行的纯净样本）。
        trace_dir = os.environ.get("CIVIL_QA_TRACE_DIR") or trace_dir
        with observe_trace(
            name="qa.run",
            kind=kind,
            session_id=session_id,
            question=question,
            model=self.cfg.llm.model,
            provider=self.cfg.llm.provider,
            meta=trace_meta,
        ) as tr:
            res = self._run(question, session_id, trace_dir, on_event, history, source)
            res.trace_id = tr.id
            tr.set_session(res.session_id)
            tr.finish(res)
            return res

    def _run(
        self,
        question: str,
        session_id: str | None = None,
        trace_dir: str | Path = "logs",
        on_event=None,
        history: list[dict] | None = None,
        trace_source: str = "qa",
    ) -> RunResult:
        tracer = Tracer(
            trace_path_for(trace_dir, trace_source),
            session_id,
            on_event=on_event,
            source=trace_source,
        )
        sid = tracer.session_id
        t0 = time.time()
        tracer.event("start", question=question)

        # 前置分支：超范围问题不进循环，直接引导
        blocked = out_of_scope(question)
        if blocked:
            ans = SCOPE_GUIDANCE.get(blocked, "该问题超出本系统的民事法律咨询范围。") + "\n\n" + DISCLAIMER
            tracer.event("blocked", reason=blocked)
            return RunResult(
                status="blocked",
                answer=ans,
                elapsed_s=time.time() - t0,
                checks=[f"scope:{blocked}"],
                trace_path=str(tracer.path),
                session_id=sid,
            )

        smalltalk = is_smalltalk(question)
        intent = analyze(question)
        tracer.event("intent", **intent.to_dict())
        state = LoopState(start_ts=time.time())
        pool = EvidencePool()
        messages: list[dict] = [
            {"role": "system", "content": build_system_prompt()},
        ]
        # 多轮投影：只回填最近若干轮，且对单条长度设上限，防止上下文被历史挤爆。
        # 100 万窗口下这两项可以放宽，但仍要设上限——历史无界增长会让每轮请求线性变贵。
        hp = max(1, int(getattr(self.cfg.loop, "history_pairs", 6)))
        hmax = max(200, int(getattr(self.cfg.loop, "history_max_chars", 800)))
        for h in (history or [])[-hp * 2 :]:
            content = str(h.get("content") or "").strip()
            if content:
                messages.append({"role": h.get("role", "user"), "content": content[:hmax]})
        messages.append({"role": "user", "content": f"用户问题：{question}"})
        ever_searched = False
        attempts = 0
        nudge_sent = False
        zero_nudge_sent = False

        while True:
            state.turn += 1
            gate = self.gates.evaluate(state, time.time())
            if gate.triggered:
                tracer.event("gate_triggered", gate=gate.name, reason=gate.reason, turn=state.turn)
                return self._degrade(gate.name, gate.reason, pool, state, tracer, t0)

            # 检索预算过半仍未交卷 -> 强制提醒（只发一次）
            if attempts == 0 and state.actions >= 4 and not nudge_sent and not smalltalk:
                nudge_sent = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "［系统提示］检索预算已用去大半，你尚未提交任何答案。"
                            "请立即基于现有证据调用 submit_answer；"
                            "若证据确实不足，请在答案中说明已检索范围并声明无法回答。"
                        ),
                    }
                )
                tracer.event("nudge", actions=state.actions)

            # 零新增证据的强提醒：必须在门控判定**之前**给模型一次改口机会。
            #
            # 门控在每轮开头评估，而 no_progress_rounds 默认 2 —— 模型第二次零新增检索后，
            # 下一轮开门就已被判降级，上一轮追加的那句温和提示根本没机会起作用
            # （实测 100 题里 95 题这样降级）。模型真正需要的是「不要再查了，直接作答」这条明确指令。
            if state.new_evidence_per_round and state.new_evidence_per_round[-1] == 0 and not zero_nudge_sent:
                zero_nudge_sent = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "［系统提示］上一轮检索没有新增任何条文。重复相同或近似的查询不会带来新证据。"
                            "请立即调用 submit_answer 基于现有条文作答；"
                            "若现有条文确实不足以回答，就在答案中说明已检索范围并声明无法回答。"
                            "禁止再发起检索。"
                        ),
                    }
                )
                tracer.event("nudge_zero", actions=getattr(state, "actions", 0))

            runtime = Runtime(question=question, evidence=pool, turn=state.turn)
            decision = self.driver.decide(
                _trim(messages, self.cfg.loop.history_pairs, self.context_limit), runtime
            )
            state.tokens += estimate_tokens(messages, decision.raw)
            if decision.args.get("_completion_tokens"):
                state.tokens += int(decision.args["_completion_tokens"])
            tracer.event(
                "decision",
                turn=state.turn,
                tool=decision.tool,
                valid=decision.valid,
                error=decision.error,
                args={k: v for k, v in decision.args.items() if not k.startswith("_")},
            )

            # 协议层纠偏：非法输出不炸链路，反馈后继续
            if not decision.valid:
                state.actions += 1
                messages.append(assistant_message(decision) if decision.raw else {"role": "assistant", "content": "(空)"})
                messages.append({"role": "user", "content": protocol_error_message(decision.error)})
                continue

            # 首轮强制交检索计划（寒暄类除外）
            if state.turn == 1 and not smalltalk and decision.tool != "submit_plan":
                messages.append(assistant_message(decision))
                messages.append(
                    {
                        "role": "user",
                        "content": "［协议纠偏］第一轮必须提交检索计划 submit_plan，不得直接作答。请给出 1-4 条互不相同的检索查询。",
                    }
                )
                continue

            if decision.tool == "submit_plan":
                # 同 search_knowledge：零新增提醒之后不再执行任何检索动作
                if zero_nudge_sent:
                    rejected = state.rejected_actions + 1
                    state.rejected_actions = rejected
                    if rejected > 2:
                        # 提醒 + 拒绝都不管用，说明模型已经卡死在「只会检索」的模式里。
                        # 此时继续放行只会烧 token，直接走降级出口（附已检索条文）。
                        tracer.event("gate_triggered", gate="stuck_on_search", reason="零新增后仍反复请求检索", turn=state.turn)
                        return self._degrade(
                            "stuck_on_search", "零新增证据后仍反复请求检索", pool, state, tracer, t0
                        )
                    messages.append(assistant_message(decision))
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "［动作被拒］已有检索轮次零新增证据，系统不再执行检索计划。"
                                "请立即调用 submit_answer。"
                            ),
                        }
                    )
                    tracer.event("search_rejected", reason="zero_new_evidence", tool="submit_plan")
                    continue
                queries = self._dedupe(decision.queries)[: self.cfg.loop.max_plan_queries]
                if not queries:
                    messages.append(assistant_message(decision))
                    messages.append({"role": "user", "content": "［协议纠偏］检索计划为空。请给出 1-4 条具体查询。"})
                    continue
                results = self._search(queries, state, tracer, intent)
                ever_searched = True
                new = pool.add_many([r["evidence"] for r in results])
                self._after_search(state, new, tracer)
                messages.append(assistant_message(decision))
                messages.append(
                    {
                        "role": "user",
                        "content": self._observation(results, new, len(pool)),
                    }
                )
                continue

            if decision.tool == "search_knowledge":
                q = decision.query
                if not q:
                    messages.append(assistant_message(decision))
                    messages.append({"role": "user", "content": "［协议纠偏］query 不能为空。"})
                    continue
                # 硬性约束：已经提醒过「零新增、禁止再检索」之后，模型若仍然发起检索，
                # 直接拒绝该动作而不是放行。
                #
                # 为什么不能只靠提示：实测中模型在收到 nudge_zero 后仍然继续检索
                # （同一 query 第 3、4 次），随后被 no_progress 判降级。
                # 文本提醒对已陷入重复模式的模型无效，必须由代码强制收口。
                # 这不是绕过门控，而是把「不再有进展的动作」在执行前就拦下，
                # 让模型只剩「作答」这一条路可走。
                if zero_nudge_sent and decision.tool == "search_knowledge":
                    rejected = state.rejected_actions + 1
                    state.rejected_actions = rejected
                    # 拒绝也要有上限。
                    #
                    # 实测踩过的坑：只拒绝、不设上限时，模型会把「被拒」当成普通反馈，
                    # 继续每轮请求检索，直到 max_turns 才被拦下——100 题对照里
                    # 67/68 个会话都栽在这里，累计 444 次无效拒绝，纯粹烧 token。
                    # 拒绝两次后直接走降级出口，把「已检索条文」交给用户核对。
                    if rejected > 2:
                        tracer.event(
                            "gate_triggered",
                            gate="stuck_on_search",
                            reason="零新增后仍反复请求检索",
                            turn=state.turn,
                        )
                        return self._degrade(
                            "stuck_on_search",
                            "零新增证据后仍反复请求检索",
                            pool,
                            state,
                            tracer,
                            t0,
                        )
                    messages.append(assistant_message(decision))
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "［动作被拒］已有检索轮次零新增证据，系统不再执行检索。"
                                "你只能调用 submit_answer：基于现有条文作答，"
                                "或在答案中说明已检索范围并声明无法回答。"
                            ),
                        }
                    )
                    tracer.event("search_rejected", query=q[:120], reason="zero_new_evidence")
                    continue
                results = self._search([q], state, tracer, intent)
                ever_searched = True
                new = pool.add_many([r["evidence"] for r in results])
                self._after_search(state, new, tracer)
                messages.append(assistant_message(decision))
                messages.append({"role": "user", "content": self._observation(results, new, len(pool))})
                continue

            # submit_answer
            attempts += 1
            verdict = self.verifier.verify(
                decision.answer,
                evidence_ids=pool.ids,
                ever_searched=ever_searched,
                question=question,
            )
            tracer.event(
                "verify",
                attempt=attempts,
                status=verdict.status,
                step=verdict.step,
                checks=verdict.checks,
                citations=[c.article_id for c in verdict.citations],
                stripped=verdict.stripped,
            )

            if verdict.status == "pass":
                return self._finish(verdict, state, tracer, t0, pool, attempts)
            if verdict.status == "give_up":
                return self._finish(verdict, state, tracer, t0, pool, attempts)

            # 打回重写：反馈以消息形式回注，模型下一轮必然看到
            messages.append(assistant_message(decision))
            messages.append({"role": "user", "content": verdict.feedback})
            if attempts >= 1 + self.cfg.loop.verify_max_retries:
                give = VerdictResult(
                    status="give_up",
                    answer=(
                        "抱歉，本次回答未通过引用核验。为避免给出无法核实依据的法律结论，"
                        "本系统暂不作答。" + ("\n\n" + DISCLAIMER)
                    ),
                    checks=["retry_exhausted"],
                    step="retry_exhausted",
                )
                return self._finish(give, state, tracer, t0, pool, attempts)

    # ---------------- 内部方法 ----------------

    def _search(self, queries: list[str], state: LoopState, tracer: Tracer, intent=None) -> list[dict]:
        out: list[dict] = []
        for raw_q in queries:
            # 模型常在查询里「猜条号」（如第七百一十三条）。这是臆测而非事实，
            # 若原样送进检索，条号通道会把它当成硬命中并放大噪声，必须先剥离。
            q = _ARTICLE_MENTION.sub("", raw_q).strip() or raw_q
            hits = self.retriever.search(
                q, self.cfg.retrieval.top_k, intent=intent, use_domain_prior=self.cfg.retrieval.domain_prior
            )
            ids = [h.article.id for h in hits]
            state.fingerprints.append(_fingerprint(q, ids))
            state.actions += 1
            # raw_query 也落轨迹：否则「模型写了条号被剥掉」这件事在实验数据里看不见
            tracer.event(
                "search",
                query=q,
                raw_query=raw_q,
                stripped=bool(_ARTICLE_MENTION.search(raw_q)),
                hits=ids,
                top_scores=[round(h.score, 4) for h in hits[:3]],
                sources=[h.source for h in hits[:3]],
                retrieval=getattr(self.retriever, "health", {}),
            )
            for h in hits:
                ev = Evidence.from_article(h.article, q, state.turn, h.score, h.source)
                out.append({"evidence": ev, "id": ev.id, "text": ev.text})
        # 同一轮内按证据 ID 去重，保留得分最高者
        best: dict[str, dict] = {}
        for r in out:
            cur = best.get(r["id"])
            if cur is None or r["evidence"].score > cur["evidence"].score:
                best[r["id"]] = r
        return list(best.values())

    def _after_search(self, state: LoopState, new_count: int, tracer: Tracer) -> None:
        state.new_evidence_per_round.append(new_count)
        if new_count == 0:
            state.no_progress_rounds += 1
        else:
            state.no_progress_rounds = 0
        tracer.event("evidence_delta", new=new_count, no_progress_rounds=state.no_progress_rounds)

    def _observation(self, results: list[dict], new_count: int, total: int) -> str:
        cap = self.cfg.loop.observation_max_chars
        blocks = []
        for r in sorted(results, key=lambda x: -x["evidence"].score)[:12]:
            text = r["text"]
            if len(text) > cap:
                text = text[:cap] + "\n……（已截尾）"
            blocks.append(f'<evidence id="{r["id"]}">\n{text}\n</evidence>')
        head = f"［检索结果］本轮新增 {new_count} 条，证据池累计 {total} 条。"

        # 零新增时的引导必须与正常情况不同。
        # 原先两种情况都说「不足再用 search_knowledge 补查一次」，模型于是把同一道题
        # 原样再检索一遍（实测：同一 query 连发 3 次、新增 0 条，最后被判 no_progress 降级）。
        # 这是提示词层的缺陷，不是门控的：门控只是如实拦下了一次没有进展的循环。
        if new_count == 0:
            tail = (
                "\n\n［重要］本轮没有检索到任何新条文——已检索过的内容不会因为再查一次而变多。"
                "请立即基于现有证据调用 submit_answer；"
                "若现有条文确实不足以回答，就说明缺少哪一类依据，并列出可核对的现有条文。"
                "**不要再用相同或近似的查询检索。**"
            )
        else:
            tail = (
                "\n\n［请判断］现有证据是否足以作答：足够则立即调用 submit_answer；"
                "不足再用 search_knowledge 补查一次，并说明还缺哪一类条文。"
            )
        return head + "\n" + "\n".join(blocks) + tail

    @staticmethod
    def _dedupe(items: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for x in items:
            k = "".join(ch for ch in x if ch.isalnum())
            if k and k not in seen:
                seen.add(k)
                out.append(x)
        return out

    def _finish(self, verdict: VerdictResult, state: LoopState, tracer: Tracer, t0: float, pool: EvidencePool, attempts: int) -> RunResult:
        answer = verdict.answer
        if verdict.status == "pass" and answer and DISCLAIMER not in answer:
            answer = answer.rstrip() + "\n\n> " + DISCLAIMER
        tracer.event(
            "final",
            status=verdict.status,
            rounds=state.turn,
            tokens=state.tokens,
            citations=[c.article_id for c in verdict.citations],
        )
        return RunResult(
            status="passed" if verdict.status == "pass" else "give_up",
            answer=answer,
            citations=verdict.citations,
            rounds=state.turn,
            tokens=state.tokens,
            elapsed_s=time.time() - t0,
            attempts=attempts,
            evidence_ids=pool.id_list(),
            checks=verdict.checks,
            trace_path=str(tracer.path),
            session_id=tracer.session_id,
        )

    def _degrade(self, gate: str, reason: str, pool: EvidencePool, state: LoopState, tracer: Tracer, t0: float) -> RunResult:
        answer = (
            f"抱歉，本次回答未能完成。系统在第 {state.turn} 轮触发资源门控【{gate}】（{reason}），"
            "为避免在证据不足时给出不可靠的法律结论，暂不作答。你可以补充更具体的事实（时间、金额、合同约定等）后重试。"
        )
        citations: list[Citation] = []
        if len(pool) > 0:
            answer += f"\n\n已检索到 {len(pool)} 条相关条文，可供你自行核对："
            for ev in sorted(pool.items.values(), key=lambda x: x.article_no)[:3]:
                citations.append(
                    Citation(
                        article_id=ev.id,
                        law=ev.law,
                        article_no=ev.article_no,
                        article_no_cn=ev.article_no_cn,
                        snippet=ev.text[:120].replace("\n", " "),
                    )
                )
                answer += f"\n- {ev.id}"
        answer += "\n\n> " + DISCLAIMER
        tracer.event("final", status="degraded", rounds=state.turn, tokens=state.tokens, gate=gate)
        return RunResult(
            status="degraded",
            answer=answer,
            citations=citations,
            rounds=state.turn,
            tokens=state.tokens,
            elapsed_s=time.time() - t0,
            gate=gate,
            gate_reason=reason,
            evidence_ids=pool.id_list(),
            checks=[f"gate:{gate}"],
            trace_path=str(tracer.path),
            session_id=tracer.session_id,
        )
