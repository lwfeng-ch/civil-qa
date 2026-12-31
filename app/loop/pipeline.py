"""固定流水线（Fixed Pipeline）：单次改写 → 单次检索 → 单次生成。

为什么需要它
------------
开题报告的核心设计是「双模式对照实验」：在同一套语料与检索层上，
比较固定流水线 RAG 与 Agent Loop 的完成率、引用正确率、幻觉率、拒答准确率、耗时与成本。
没有这条基线，论文就无法回答「Agent Loop 到底带来了什么」——
只能证明系统能用，不能证明架构选择是对的。

公平性约束（这是本模块的立身之本，改动前必读）
----------------------------------------------
1. **共用检索层**：`Retriever` 是同一个。流水线不降级成纯 BM25，
   也不丢掉向量/精排/条号通道。否则测出来的是「检索差异」而不是「编排差异」。
2. **共用验收层**：`Verifier` 是同一个。流水线同样要走五步判定树，
   同样会因悬空引用被拦。固定流水线只能用原先的证据重写。
3. **共用重试次数上限**：公平实验按 Loop 配置限制验收重试次数，
   非法动作另允许一次纠正。历史模式仍只允许一次重试。
4. **共用提示词版本**：流水线的系统提示词来自同一个 `build_system_prompt()`，
   只在「可用动作」上不同（流水线不给 search_knowledge / submit_plan）。

刻意与 Loop 不同的地方（这些就是被测变量）
------------------------------------------
- 只有一轮 LLM 决策，不允许多轮补充检索；
- 没有门控（不测 doom_repeats / no_progress，因为没有循环）；
- 重试时不再检索，只让模型基于同一批证据改写。

输出
----
返回与 `Engine` 相同结构的 `RunResult`，因此评测器（`app/eval.py`）与
`scripts/run_eval.py` 无需任何分支即可跑两种模式。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import consultation
from ..applicability.rerank import switch_on as applicability_enabled
from ..config import Config
from ..guard.breaker import ServiceDegraded
from ..observe.context import trace as observe_trace
from ..retrieval.hybrid import Retriever, search_recorded
from ..retrieval.understanding import analyze, analyze_with_history
from ..verify.verdict import DISCLAIMER, Verifier, is_smalltalk, out_of_scope
from .engine import SCOPE_GUIDANCE, prepare_submission
from . import degraded, focused, grounded
from .driver import Driver, Runtime, build_driver, estimate_tokens
from .evidence import Evidence, EvidencePool
from .protocol import (
    assistant_message,
    build_system_prompt,
    fair_prompt_enabled,
    protocol_error_message,
    retrieval_question,
)
from .trace import Tracer, trace_path_for


@dataclass
class PipelineResult:
    """与 `Engine` 的 RunResult 保持字段兼容，便于评测层统一消费。"""

    status: str = "give_up"
    answer: str = ""
    citations: list = field(default_factory=list)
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
    # 模式标记：评测报告与论文表格按此分组，避免两种模式的数据混在一起
    mode: str = "pipeline"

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
            "mode": self.mode,
        }


class FixedPipeline:
    """固定流水线编排器。接口与 `Engine.run` 对齐，可直接互换。"""

    MAX_RETRY = 1  # 历史流水线的总重试次数，公平模式下仅用于协议和传输错误

    def __init__(
        self,
        cfg: Config,
        retriever: Retriever | None = None,
        driver: Driver | None = None,
    ) -> None:
        self.cfg = cfg
        self.retriever = retriever or Retriever(cfg)
        self.driver = driver or build_driver(cfg)
        self.verifier = Verifier(self.retriever, cfg.verify)

    def run(
        self,
        question: str,
        session_id: str | None = None,
        trace_dir: str | Path = "logs",
        on_event: Any = None,
        history: list[dict] | None = None,
        trace_kind: str = "",
        trace_meta: dict | None = None,
        trace_source: str = "",
    ) -> PipelineResult:
        kind = trace_kind or ("chat" if session_id else "qa")
        source = trace_source or kind
        import os

        trace_dir = os.environ.get("CIVIL_QA_TRACE_DIR") or trace_dir
        with observe_trace(
            name="qa.pipeline",
            kind=kind,
            session_id=session_id,
            question=question,
            model=self.cfg.llm.model,
            provider=self.cfg.llm.provider,
            meta={**(trace_meta or {}), "mode": "pipeline"},
        ) as tr:
            with consultation.context(question, history):
                res = self._run(question, session_id, trace_dir, on_event, history, source)
            res.trace_id = tr.id
            tr.set_session(res.session_id)
            tr.finish(res)
            return res

    def _run(
        self,
        question: str,
        session_id: str | None,
        trace_dir: str | Path,
        on_event: Any,
        history: list[dict] | None,
        trace_source: str,
    ) -> PipelineResult:
        tracer = Tracer(
            trace_path_for(trace_dir, trace_source),
            session_id,
            on_event=on_event,
            source=trace_source,
        )
        sid = tracer.session_id
        t0 = time.time()
        consultation.start_budget(t0 + float(self.cfg.loop.wall_time_s))
        tracer.event("start", question=question, mode="pipeline")

        # 与 Loop 完全一致的前置分支：超范围与寒暄都不进检索
        blocked = out_of_scope(question)
        if blocked:
            ans = SCOPE_GUIDANCE.get(blocked, "该问题超出本系统的民事法律咨询范围。") + "\n\n" + DISCLAIMER
            tracer.event("blocked", reason=blocked)
            return PipelineResult(
                status="blocked",
                answer=ans,
                elapsed_s=time.time() - t0,
                checks=[f"scope:{blocked}"],
                trace_path=str(tracer.path),
                session_id=sid,
            )

        smalltalk = is_smalltalk(question)
        fair = fair_prompt_enabled()
        intent = analyze_with_history(question, history) if fair else analyze(question)
        tracer.event("intent", **intent.to_dict())
        pool = EvidencePool()
        messages: list[dict] = [{"role": "system", "content": build_system_prompt(pipeline=True)}]
        if fair:
            # 与循环使用相同的历史窗口，排除超长历史和额外消息字段的影响。
            hp = max(1, int(getattr(self.cfg.loop, "history_pairs", 6)))
            hmax = max(200, int(getattr(self.cfg.loop, "history_max_chars", 800)))
            for h in (history or [])[-hp * 2:]:
                content = str(h.get("content") or "").strip()
                if content:
                    messages.append({"role": h.get("role", "user"), "content": content[:hmax]})
        elif history:
            messages.extend(history)
        messages.append({"role": "user", "content": f"用户问题：{question}" if fair else question})

        res = PipelineResult(session_id=sid, trace_path=str(tracer.path), mode="pipeline")
        deadline = consultation.deadline()
        if fair:
            deadline = min(deadline or float("inf"), t0 + float(self.cfg.loop.wall_time_s))

        def expired() -> bool:
            return consultation.expired() or bool(fair and deadline is not None and time.time() >= deadline)

        def interrupted(reason: str = "模型服务连接中断") -> PipelineResult:
            res.status = "degraded"
            timed_out = expired()
            res.gate = "wall_time" if timed_out else ("transport_failure" if fair else "llm_error")
            res.gate_reason = "问答时间已用尽" if timed_out else reason
            res.checks = [f"gate:{res.gate}"]
            res.evidence_ids = pool.id_list()
            if fair:
                res.answer = "本次未能生成可核验的答复，请稍后重试。\n\n" + DISCLAIMER
            else:
                res.answer, res.citations = degraded.delivery(res.gate, pool, self.retriever, reason)
            tracer.event("final", status=res.status, reason=res.gate_reason)
            return self._finish(res, t0, tracer)

        # ---- 第 1 步：检索（单次，意图直接来自查询理解，不经过模型规划）----
        if not smalltalk:
            queries = [retrieval_question(question, history)] if fair else self._expand_queries(question, intent)
            tracer.event("plan", mode="pipeline", queries=queries)
            # 默认配置保留旧检索器的 (query, top_k, intent) 签名。打开实验时
            # 与 Loop 使用同一先验设置及原始问题，不用改写后的子查询抽取事实。
            options = {}
            if fair or not self.cfg.retrieval.domain_prior or applicability_enabled():
                options = {"use_domain_prior": self.cfg.retrieval.domain_prior, "question": question or None}
            for q in queries:
                if expired():
                    return interrupted()
                hits, retrieval = search_recorded(
                    self.retriever, q, top_k=self.cfg.retrieval.top_k, intent=intent, **options
                )
                extra = {}
                if focused.enabled():
                    hits, added = focused.expand(self.retriever, hits, question)
                    extra["linked_articles"] = added
                degraded.record([h.article.id for h in hits])
                pool.add_many([self._to_evidence(h, q) for h in hits])
                details = {"article_ids": [h.article.id for h in hits]} if fair else {}
                tracer.event("search", query=q, hits=len(hits), retrieval=retrieval, **details, **extra)
            messages.append(
                {
                    "role": "user",
                    "content": focused.evidence_block(pool, tracer, question) if focused.enabled()
                    else self._evidence_block(pool, fair=fair),
                }
            )
        res.evidence_ids = pool.id_list()

        # ---- 第 2 步：生成（单轮）----
        attempt = submissions = invalid_actions = transport_failures = 0
        verdict = None
        max_calls = self.cfg.loop.max_turns if fair else 1 + self.MAX_RETRY
        while attempt < max_calls:
            sent = prepare_submission(messages, question, pool, self.cfg.verify)
            if expired():
                return interrupted()
            attempt += 1
            if not fair:
                res.attempts = attempt
            res.rounds = attempt
            try:
                decision = self.driver.decide(sent, Runtime(question, pool, attempt if fair else 1, deadline))
            except Exception as e:  # noqa: BLE001
                if degraded.enabled():
                    if isinstance(e, ServiceDegraded):
                        raise
                    if isinstance(e, degraded.NETWORK_ERRORS):
                        return interrupted(degraded.transport_reason(e))
                res.status = "degraded"
                res.gate = "llm_error"
                ctx = consultation.current()
                res.gate_reason = "模型服务暂时不可用" if ctx and ctx.features else str(e)[:200]
                res.answer = "模型服务暂时不可用，请稍后重试。\n\n" + DISCLAIMER
                tracer.event("final", status="degraded", reason=res.gate_reason)
                return self._finish(res, t0, tracer)

            res.tokens += estimate_tokens(sent, decision.raw or "")
            extra = {"args": decision.args} if grounded.enabled() and trace_source == "eval" else {}
            if decision.repair_layer == "answer_shape":
                extra["repair_layer"] = decision.repair_layer
            tracer.event("decision", tool=decision.tool, valid=decision.valid, **extra)

            if fair and decision.transport_error:
                transport_failures += 1
                tracer.event("decision_transport_error", turn=attempt, n=transport_failures)
                if transport_failures >= 3 or attempt >= max_calls or expired():
                    return interrupted()
                remaining = max(0.0, (deadline or time.time()) - time.time())
                time.sleep(min(2 ** transport_failures, 6, remaining))
                continue
            transport_failures = 0
            if degraded.enabled() and decision.transport_error:
                if attempt <= self.MAX_RETRY and attempt < max_calls and not consultation.expired():
                    continue
                return interrupted()

            # 非法动作不能触发第二次检索。公平模式与验收重试分开计数。
            if not decision.valid or decision.tool != "submit_answer":
                invalid_actions += 1
                tracer.event(
                    "pipeline_limit",
                    reason=f"模型请求 {decision.tool or 'invalid'}，流水线不提供该动作",
                )
                if attempt >= max_calls or invalid_actions > self.MAX_RETRY:
                    res.status = "give_up"
                    if fair:
                        res.gate = "pipeline_limit"
                        res.checks = ["gate:pipeline_limit"]
                        res.answer = "本次未能生成可核验的答复，请稍后重试。\n\n" + DISCLAIMER
                    else:
                        res.answer = protocol_error_message(decision.error) + "\n\n" + DISCLAIMER
                    tracer.event("final", status="give_up", reason="pipeline_limit")
                    return self._finish(res, t0, tracer)
                messages.append(assistant_message(decision))
                correction = (
                    "请仅输出一个 submit_answer 对象，args.answer 为中文答复字符串。"
                    "不能追加检索。仅使用已提供且直接相关的依据，证据不足时说明局限。"
                    if fair else
                    "［流程约束］本流程只允许一次检索与一次作答，不能追加检索。"
                    "请立即基于上述条文调用 submit_answer；若条文不足以回答，"
                    "请说明缺少哪类依据并给出可核对的现有条文。"
                )
                messages.append({"role": "user", "content": correction})
                continue

            invalid_actions = 0
            submissions += 1
            if fair:
                res.attempts = submissions
            verdict = self.verifier.verify(
                decision.answer,
                evidence_ids=pool.ids,
                ever_searched=not smalltalk if fair else bool(pool.ids),
                question=question,
            )
            grounded.review(decision, verdict, pool.ids, submissions, question=question, sent=sent)
            tracer.event("verify", attempt=res.attempts, status=verdict.status, checks=verdict.checks,
                         **focused.review_fields(verdict))
            res.checks = list(verdict.checks)

            if verdict.passed or (fair and verdict.status == "give_up"):
                res.status = "passed" if verdict.passed else "give_up"
                res.answer = verdict.answer
                if fair and verdict.passed and res.answer and DISCLAIMER not in res.answer:
                    res.answer = res.answer.rstrip() + "\n\n> " + DISCLAIMER
                res.citations = list(verdict.citations)
                extra = {"citations": [c.article_id for c in res.citations]} if grounded.enabled() else {}
                tracer.event("final", status=res.status, attempt=res.attempts, **extra)
                return self._finish(res, t0, tracer)

            # 打回重写：与 Loop 一样把反馈回注，但**不再检索**（流水线没有第二次检索机会）
            if attempt < max_calls and (not fair or submissions <= self.cfg.loop.verify_max_retries):
                feedback = focused.answer_feedback(verdict, self.cfg.verify.max_refs, can_search=False)
                feedback = focused.stage_retry(messages, decision, verdict, feedback)
                tracer.event("retry", attempt=res.attempts, feedback=feedback[:300])
                continue
            break

        # 公平模式与 Loop 同样拒绝交付被打回的草稿，不把候选证据计入最终引用。
        if fair:
            res.status = "give_up"
            res.gate = "verify_exhausted"
            res.checks = ["retry_exhausted"]
            res.answer = (
                "抱歉，本次回答未通过引用核验。为避免给出无法核实依据的法律结论，"
                "本系统暂不作答。\n\n" + DISCLAIMER
            )
            tracer.event("final", status=res.status, reason=res.gate)
            return self._finish(res, t0, tracer)

        # 历史模式的降级出口。
        res.status = "degraded"
        res.gate = "verify_exhausted"
        res.gate_reason = "；".join((verdict.checks if verdict else [])[:3])
        parts = ["未能在限定轮次内给出通过验收的答案。"]
        from ..answer_quality import enabled as quality_enabled
        if verdict and verdict.answer and not quality_enabled() and not (
            consultation.enabled("facts") or consultation.enabled("plan") or consultation.trial_enabled()
        ):
            parts.append(verdict.answer)
        visible = degraded.display_pool(pool, self.retriever)
        if visible.ids:
            parts.append("已检索到以下条文，可自行核对：")
            parts.append(visible.render_all(limit=self.cfg.verify.max_refs))
        res.answer = "\n\n".join(parts) + "\n\n" + DISCLAIMER
        res.citations = list(verdict.citations) if verdict else []
        if consultation.trial_enabled():
            res.citations = [c for c in res.citations if c.article_id in visible.items]
        tracer.event("final", status="degraded", reason=res.gate)
        return self._finish(res, t0, tracer)

    # ---------------- 辅助 ----------------

    def _finish(self, res: PipelineResult, t0: float, tracer: Tracer) -> PipelineResult:
        res.elapsed_s = time.time() - t0
        return res

    def _expand_queries(self, question: str, intent) -> list[str]:
        """固定流水线的「查询改写」。

        刻意做得简单：原句 + 查询理解抽出的编/章关键词。
        若这里用模型改写，就等于给流水线额外加了一次 LLM 调用，
        耗时与成本不在同一量级，对照就失去意义。
        """
        qs = [question]
        for name in (getattr(intent, "parts", []) or [])[:2]:
            if name and name not in question:
                qs.append(f"{name} {question}")
        return qs[: max(1, self.cfg.loop.max_plan_queries)]

    @staticmethod
    def _to_evidence(hit, query: str):
        return Evidence.from_article(hit.article, query=query, rnd=1, score=hit.score, source=hit.source)

    @staticmethod
    def _evidence_block(pool: EvidencePool, *, fair: bool = False) -> str:
        if fair:
            if not pool.ids:
                return "［检索结果］未命中条文。请用 submit_answer 说明依据不足，不得虚构条文。"
            return "［检索结果］以下为本次可用条文。请直接提交 submit_answer。\n" + pool.render_all()
        if not pool.ids:
            return "［检索结果］未命中任何条文。若无法依据条文回答，请直接说明范围。"
        return "［检索结果］以下条文来自本次检索，引用时必须使用其 id：\n" + pool.render_all()
