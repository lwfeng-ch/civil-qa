"""受控智能体循环：门控 -> 决策 -> 工具执行 -> 观察回填 -> 验收。

模型只保留「规划检索」与「提交答案」两项权力；停机、合格判定、引用可信度
全部由本模块与 verify 层以确定性代码执行。
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Config
from ..retrieval.hybrid import Retriever
from ..retrieval.understanding import analyze
from ..verify.verdict import DISCLAIMER, Citation, Verifier, VerdictResult, is_smalltalk, out_of_scope
from .driver import Driver, Runtime, build_driver, estimate_tokens
from .evidence import Evidence, EvidencePool
from .gates import GateEvaluator, LoopState
from .protocol import build_system_prompt, parse_decision, protocol_error_message
from .trace import Tracer

SCOPE_GUIDANCE = {
    "刑事法律问题": "本系统面向民事法律咨询，刑事案件涉及侦查、批捕、量刑等程序，不适合由本系统给出判断。建议立即咨询执业律师或拨打当地法律援助热线。",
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
        }


def _fingerprint(query: str, ids: list[str]) -> str:
    """动作指纹：查询归一 + 结果集签名。

    只比对查询串会漏判——模型换个同义词，字符串不同但检索结果完全一致。
    叠加结果集签名后，「等价动作」才判得准。
    """
    norm = "".join(ch for ch in query if ch.isalnum())
    sig = hashlib.md5(("|".join(sorted(ids))).encode("utf-8")).hexdigest()[:12]
    return f"{norm}:{sig}"


def _trim(messages: list[dict], keep_pairs: int = 6) -> list[dict]:
    if len(messages) <= 2 + keep_pairs * 2:
        return messages
    return [messages[0], messages[1]] + messages[-(keep_pairs * 2) :]


class Engine:
    def __init__(self, cfg: Config, retriever: Retriever | None = None, driver: Driver | None = None) -> None:
        self.cfg = cfg
        self.retriever = retriever or Retriever(cfg)
        self.driver = driver or build_driver(cfg)
        self.verifier = Verifier(self.retriever, cfg.verify)
        self.gates = GateEvaluator(cfg.loop)

    def run(
        self,
        question: str,
        session_id: str | None = None,
        trace_dir: str | Path = "logs",
        on_event=None,
        history: list[dict] | None = None,
    ) -> RunResult:
        tracer = Tracer(Path(trace_dir) / "traces.jsonl", session_id, on_event=on_event)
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
        # 多轮投影：只回填最近若干轮，且对单条长度设上限，防止上下文被历史挤爆
        for h in (history or [])[-10:]:
            content = str(h.get("content") or "").strip()
            if content:
                messages.append({"role": h.get("role", "user"), "content": content[:800]})
        messages.append({"role": "user", "content": f"用户问题：{question}"})
        ever_searched = False
        attempts = 0
        last_verdict: VerdictResult | None = None

        while True:
            state.turn += 1
            gate = self.gates.evaluate(state, time.time())
            if gate.triggered:
                tracer.event("gate_triggered", gate=gate.name, reason=gate.reason, turn=state.turn)
                return self._degrade(gate.name, gate.reason, pool, state, tracer, t0)

            runtime = Runtime(question=question, evidence=pool, turn=state.turn)
            decision = self.driver.decide(_trim(messages), runtime)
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
                messages.append({"role": "assistant", "content": decision.raw or "(空)"})
                messages.append({"role": "user", "content": protocol_error_message(decision.error)})
                continue

            # 首轮强制交检索计划（寒暄类除外）
            if state.turn == 1 and not smalltalk and decision.tool != "submit_plan":
                messages.append({"role": "assistant", "content": decision.raw})
                messages.append(
                    {
                        "role": "user",
                        "content": "［协议纠偏］第一轮必须提交检索计划 submit_plan，不得直接作答。请给出 1-4 条互不相同的检索查询。",
                    }
                )
                continue

            if decision.tool == "submit_plan":
                queries = self._dedupe(decision.queries)[: self.cfg.loop.max_plan_queries]
                if not queries:
                    messages.append({"role": "assistant", "content": decision.raw})
                    messages.append({"role": "user", "content": "［协议纠偏］检索计划为空。请给出 1-4 条具体查询。"})
                    continue
                results = self._search(queries, state, tracer, intent)
                ever_searched = True
                new = pool.add_many([r["evidence"] for r in results])
                self._after_search(state, new, tracer)
                messages.append({"role": "assistant", "content": decision.raw})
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
                    messages.append({"role": "assistant", "content": decision.raw})
                    messages.append({"role": "user", "content": "［协议纠偏］query 不能为空。"})
                    continue
                results = self._search([q], state, tracer, intent)
                ever_searched = True
                new = pool.add_many([r["evidence"] for r in results])
                self._after_search(state, new, tracer)
                messages.append({"role": "assistant", "content": decision.raw})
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
            last_verdict = verdict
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
            messages.append({"role": "assistant", "content": decision.raw})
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
        for q in queries:
            hits = self.retriever.search(
                q, self.cfg.retrieval.top_k, intent=intent, use_domain_prior=self.cfg.retrieval.domain_prior
            )
            ids = [h.article.id for h in hits]
            state.fingerprints.append(_fingerprint(q, ids))
            state.actions += 1
            tracer.event("search", query=q, hits=ids, top_scores=[round(h.score, 4) for h in hits[:3]])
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
        return head + "\n" + "\n".join(blocks)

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
