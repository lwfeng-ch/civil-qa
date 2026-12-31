"""用户端多轮问答：仅要求 owner 身份，匿名可用。"""
from __future__ import annotations

import hashlib
import json
import queue
import threading
import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..auth.deps import auth_store, require_owner, require_permission
from ..chat.jobs import Cancelled, Job, Registry, active_job, checkpoint
from ..guard import (
    ServiceDegraded,
    backend_configured,
    guard_allow,
    guard_usage_on,
    semaphore,
    usage_backend,
)
from ..guard.quota import exceeded, retry_after_s
from ..loop.engine import RunResult
from ..observe.context import current_trace, trace as observe_trace
from ..safety.guardrails import (
    WARN,
    apply_warn,
    check_input,
    check_output,
    truncate,
)
from ..security.pii import mask
from ..verify.verdict import DISCLAIMER, Citation, strip_ref_tags
from .runtime import cfg, make_engine, retriever, sse, store

router = APIRouter(prefix="/api", tags=["chat"])

_EVENTS = {
    "start", "intent", "decision", "search", "evidence_delta",
    "verify", "gate_triggered", "blocked", "nudge",
}


class ChatReq(BaseModel):
    question: str
    session_id: str | None = None
    mode: str = "auto"


def _mask(text: str) -> tuple[str, list[str]]:
    return mask(text) if cfg().security.mask_pii else (text, [])


def _mask_history(history: list[dict]) -> list[dict]:
    # 多轮协议卫生（P0-2）：剥离 <ref/> 必须**无条件**执行，不随 PII 开关——
    # 取证（reports/diagnose-multi-turns-2026-11-07.md §四）：第 1 轮答案的
    # 标签式引用进入后续轮上下文后，模型模仿/续写时更容易输出非法 JSON
    # （multi 5/5 题第 2 轮全 degraded）。PII 脱敏语义保持原样：开关关时只剥标签。
    out: list[dict] = []
    for m in history or []:
        c = strip_ref_tags(m.get("content", ""))
        if cfg().security.mask_pii:
            c = mask(c)[0]
        out.append({**m, "content": c})
    return out


def _history_turns() -> int:
    """多轮回填轮数由配置决定，不再写死。

    之前这里硬编码 5，config.yaml 的 loop.history_pairs=12 完全不生效，
    调参无效且第 6 轮起「失忆」。clamp 是因为这个数直接乘进 messages，
    手改配置写错一个零就会把上下文撑爆。
    """
    raw = getattr(cfg().loop, "history_pairs", 12)
    try:
        pairs = int(raw)
    except (TypeError, ValueError):
        pairs = 12
    return max(1, min(50, pairs))


def _resolve_session(sid: str | None, question: str, owner: str) -> str:
    st = store()
    if sid:
        if not st.owns(sid, owner, personal_only=True):
            # 不泄露会话是否存在
            raise HTTPException(404, "会话不存在")
        return sid
    return st.create(title=question, owner_id=owner)


def _meta(res, pii_types: list[str]) -> dict:
    meta = {
        "status": res.status,
        "rounds": res.rounds,
        "tokens": res.tokens,
        "checks": res.checks,
        "trace_id": res.trace_id,
    }
    if pii_types:
        meta["pii_types"] = pii_types
    return meta


# ---------------- 运营闸门 ----------------

def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _bump_usage(owner: str, requests: int = 0, tokens: int = 0) -> None:
    """用度累加入口：后端开启写共享库（异常已在后端内吃掉），否则原 auth.db 路径。"""
    if backend_configured():
        backend = usage_backend()
        if backend is not None:
            backend.bump(owner, requests=requests, tokens=tokens)
            return
    auth_store().bump_usage(owner, requests=requests, tokens=tokens)


def _rate_block(owner: str, ip: str) -> bool:
    """owner 与 IP 两个桶都要通过：匿名 owner 删 Cookie 就是新身份。

    跨进程桶是可选后端（`CIVIL_QA_GUARD_BACKEND=sqlite`）：开关关时 guard_allow
    直接落回进程内 Limiter，与引入后端之前是同一条路径。
    """
    g = cfg().guard
    if not g.enabled:
        return False
    ok, _scope = guard_allow(owner, ip, g)
    return not ok


def _quota_block(owner: str) -> tuple[str, int] | None:
    g = cfg().guard
    if not g.enabled:
        return None
    scope = exceeded(guard_usage_on(owner), g)
    if scope:
        return scope, retry_after_s()
    return None


def _degraded(question: str, session_id: str) -> RunResult:
    """模型熔断时的降级回答：只给候选条文，不生成法律结论。"""
    hits = retriever().search(question, top_k=3)
    cits = [
        Citation(
            article_id=h.article.id,
            law=h.article.law,
            article_no=h.article.article_no,
            article_no_cn=h.article.article_no_cn,
            snippet=h.article.text[:120].replace("\n", " "),
            context=h.article.context_label(),
        )
        for h in hits
    ]
    return RunResult(
        status="degraded",
        answer="模型服务暂时不可用，先为你列出可能相关的条文，请稍后重试或咨询律师。\n\n> "
        + DISCLAIMER,
        citations=cits,
        rounds=0,
        tokens=0,
        gate="llm_breaker",
        gate_reason="模型连续失败，已熔断",
        session_id=session_id,
    )


def _degraded_traced(question: str, session_id: str) -> RunResult:
    c = cfg()
    with observe_trace(
        "qa.degraded", kind="chat", session_id=session_id, question=question,
        model=c.llm.model, provider=c.llm.provider,
    ) as active:
        res = _degraded(question, session_id)
        active.finish(res, gate="llm_breaker")
        res.trace_id = active.id
    return res


def _reject_stream(message: str, retry_after: int) -> StreamingResponse:
    """限流/配额命中时也返回 200 + SSE 错误事件：EventSource 看不到 429 的响应体。"""

    def gen():
        yield sse({
            "type": "error", "code": "rate_limited",
            "message": message, "retry_after_s": retry_after,
        })
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------- 内容护栏 ----------------

def _safety_in(text: str):
    s = cfg().safety
    if not s.enabled or not s.input_block:
        return None
    return check_input(text, max_chars=s.max_question_chars)


def _safety_out(question: str, answer: str):
    s = cfg().safety
    if not s.enabled or not s.output_block:
        return None
    return check_output(question, answer, max_chars=s.max_answer_chars)


def _finalize_answer(question: str, answer: str, warn_suffix: str, in_v=None) -> tuple[str, str]:
    """返回 (最终答案, 命中级别)。输出拦截优先于 warn。

    in_v 是输入侧的裁决：crisis 类问题在输入侧只 warn，若输出侧没有命中，
    warn 后缀必须在这里补上，否则「想死」这类提示永远不会出现。
    """
    v = _safety_out(question, answer)
    if v is not None and v.blocked:
        return v.message, v.rule
    if v is not None and v.level == WARN:
        if v.rule == "safety.answer.long":
            return truncate(answer, cfg().safety.max_answer_chars), v.rule
        return apply_warn(answer, v, warn_suffix), v.rule
    if in_v is not None and in_v.level == WARN:
        return apply_warn(answer, in_v, warn_suffix), in_v.rule
    return answer, ""


def _blocked_result(message: str, rule: str, session_id: str) -> "RunResult":
    from ..loop.engine import RunResult

    res = RunResult(
        status="blocked",
        answer=message,
        rounds=0,
        tokens=0,
        gate=rule,
        gate_reason="内容安全拦截",
        session_id=session_id,
    )
    return res


def _blocked_traced(question: str, message: str, rule: str, session_id: str):
    from ..observe.context import trace as observe_trace

    c = cfg()
    with observe_trace(
        "qa.blocked", kind="chat", session_id=session_id, question=question,
        model=c.llm.model, provider=c.llm.provider,
    ) as active:
        res = _blocked_result(message, rule, session_id)
        active.finish(res, gate=rule)
        res.trace_id = active.id
    return res


def _audit_block(request: Request, owner: str, rule: str, matched: str) -> None:
    from ..auth.deps import auth_store as _auth

    user = getattr(request.state, "user", None)
    _auth().audit(
        "safety.block",
        actor=f"u:{user['id']}" if user else owner,
        role=user.get("role", "anon") if user else "anon",
        target=rule,
        after=matched,
        ip=request.client.host if request.client else "",
        result="denied",
    )


def _blocked_stream(message: str, sid: str, rule: str, message_id: int):
    def gen():
        yield sse({
            "type": "result",
            "data": {
                "status": "blocked", "answer": message, "citations": [],
                "rounds": 0, "tokens": 0, "gate": rule, "gate_reason": "内容安全拦截",
                "session_id": sid, "message_id": message_id,
            },
        })
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat")
def chat(req: ChatReq, request: Request) -> dict:
    owner = require_owner(request)
    if _rate_block(owner, _ip(request)):
        raise HTTPException(429, "请求过于频繁，请稍后再试", headers={"Retry-After": "20"})
    quota = _quota_block(owner)
    if quota is not None:
        scope, wait = quota
        raise HTTPException(
            429,
            f"今日额度已用完（{scope}），请明天再试",
            headers={"Retry-After": str(wait)},
        )

    g = cfg().guard
    s = cfg().safety
    blocked = _safety_in(req.question)
    # 拦截路径同样先脱敏再落库：审计与消息表都不能留原文
    question, pii_types = _mask(req.question)

    # 信号量必须在落库计费之前取：拿不到许可时不能留下无回答的 user 消息，也不能扣额度。
    sem = semaphore() if g.enabled else None
    if sem is not None and not sem.acquire(timeout=g.acquire_timeout_s):
        raise HTTPException(429, "系统繁忙，请稍后再试", headers={"Retry-After": "5"})
    try:
        sid = _resolve_session(req.session_id, question, owner)
        # 历史必须在写 user 之前取：写入后再取会把本轮问题当历史重复回填
        history = _mask_history(store().history(sid, max_turns=_history_turns()))
        user_message_id = store().append(sid, "user", question)

        if blocked is not None and blocked.blocked:
            res = _blocked_traced(question, blocked.message, blocked.rule, sid)
            _audit_block(request, owner, blocked.rule, blocked.matched)
            message_id = store().append(
                sid, "assistant", res.answer, [],
                {"status": res.status, "gate": res.gate, "trace_id": res.trace_id, "user_message_id": user_message_id},
            )
            return {"session_id": sid, "message_id": message_id, "result": res.to_dict()}

        if g.enabled:
            _bump_usage(owner, requests=1)

        try:
            res = make_engine(req.mode).run(question, session_id=sid, history=history)
        except ServiceDegraded:
            res = _degraded_traced(question, sid)

        if g.enabled:
            _bump_usage(owner, tokens=res.tokens)

        # 先脱敏再检查：输出检查看的是实际会落库、会展示的文本
        answer, _ = _mask(res.answer)
        answer, out_rule = _finalize_answer(question, answer, s.warn_suffix, blocked)
        if out_rule.startswith(("safety.leak", "safety.garble")):
            res.status = "blocked"
            res.gate = out_rule
            res.gate_reason = "内容安全拦截"
            _audit_block(request, owner, out_rule, "")
        res.answer = answer
        meta = _meta(res, pii_types)
        meta["user_message_id"] = user_message_id
        if res.status == "degraded":
            meta["degraded"] = True
        message_id = store().append(
            sid, "assistant", answer, [c.to_dict() for c in res.citations], meta
        )
        return {"session_id": sid, "message_id": message_id, "result": res.to_dict()}
    finally:
        if sem is not None:
            sem.release()


@router.get("/chat/stream")
def chat_stream(question: str, request: Request, session_id: str = "", mode: str = "auto") -> StreamingResponse:
    owner = require_owner(request)
    # EventSource 拿不到 429 的响应体：限流/配额必须以 SSE 错误事件的形式回给前端。
    if _rate_block(owner, _ip(request)):
        return _reject_stream("请求过于频繁，请稍后再试", 20)
    quota = _quota_block(owner)
    if quota is not None:
        scope, wait = quota
        return _reject_stream(f"今日额度已用完（{scope}），请明天再试", wait)

    v = _safety_in(question)
    q_text, pii_types = _mask(question)
    sid = _resolve_session(session_id or None, q_text, owner)
    history = _mask_history(store().history(sid, max_turns=_history_turns()))

    if v is not None and v.blocked:
        user_message_id = store().append(sid, "user", q_text)
        res = _blocked_traced(q_text, v.message, v.rule, sid)
        _audit_block(request, owner, v.rule, v.matched)
        mid = store().append(
            sid, "assistant", res.answer, [], {"status": "blocked", "gate": v.rule, "trace_id": res.trace_id,
                                                "user_message_id": user_message_id}
        )
        return _blocked_stream(v.message, sid, v.rule, mid)

    def gen():
        q: queue.Queue = queue.Queue()

        def sink(rec: dict) -> None:
            if rec.get("event") in _EVENTS:
                q.put({"type": "event", "event": rec.get("event"), "data": rec})

        def work() -> None:
            # 信号量在工作线程内取：路由层取会让「客户端首包前断开」永久泄漏许可。
            sem = semaphore() if cfg().guard.enabled else None
            got = sem.acquire(timeout=cfg().guard.acquire_timeout_s) if sem is not None else True
            if not got:
                # 没拿到许可就没有落 user 消息、没有计额度，因此这里只需要报错，不能 release
                q.put({"type": "error", "code": "busy", "message": "系统繁忙，请稍后再试"})
                q.put(None)
                return
            try:
                user_message_id = store().append(sid, "user", q_text)
                if cfg().guard.enabled:
                    _bump_usage(owner, requests=1)
                try:
                    res = make_engine(mode).run(q_text, session_id=sid, history=history, on_event=sink)
                except ServiceDegraded:
                    res = _degraded_traced(q_text, sid)
                if cfg().guard.enabled:
                    _bump_usage(owner, tokens=res.tokens)
                answer, _ = _mask(res.answer)
                answer, out_rule = _finalize_answer(q_text, answer, cfg().safety.warn_suffix, v)
                # 只有原本通过的答案才被降级为 blocked：degraded/error 的诊断信息不能被覆盖
                if out_rule.startswith(("safety.leak", "safety.garble")) and res.status == "passed":
                    res.status = "blocked"
                    res.gate = out_rule
                    res.gate_reason = "内容安全拦截"
                res.answer = answer
                meta = _meta(res, pii_types)
                meta["user_message_id"] = user_message_id
                if res.status == "degraded":
                    meta["degraded"] = True
                message_id = store().append(
                    sid, "assistant", answer, [c.to_dict() for c in res.citations], meta
                )
                q.put({"type": "result", "data": {**res.to_dict(), "session_id": sid, "message_id": message_id}})
            except Exception as e:  # noqa: BLE001
                q.put({"type": "error", "message": str(e)})
            finally:
                if sem is not None:
                    sem.release()
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        yield sse({"type": "start", "session_id": sid})
        while True:
            try:
                item = q.get(timeout=15)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if item is None:
                break
            yield sse(item)
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


_jobs = Registry()
_PROGRESS_FIELDS = {
    "ts", "domains", "chapters", "explicit_articles", "procedural", "route", "hits", "new",
    "no_progress_rounds", "status", "step", "tool", "valid", "turn", "gate",
}


class JobRequest(BaseModel):
    question: str
    session_id: str | None = None
    request_id: UUID


def _progress(job: Job, rec: dict) -> None:
    """Only send fields used by the progress UI. Unverified drafts stay off the public stream."""
    name = rec.get("event")
    job.record(rec)
    if name not in _EVENTS:
        return
    active = current_trace()
    if active:
        job.trace_id = active.id
    data = {key: value for key, value in rec.items() if key in _PROGRESS_FIELDS}
    if name == "decision":
        args = rec.get("args") or {}
        if rec.get("tool") == "submit_plan":
            data["args"] = {"queries": [_mask(str(q))[0][:200] for q in (args.get("queries") or [])[:8]]}
        elif rec.get("tool") == "search_knowledge":
            data["args"] = {"query": _mask(str(args.get("query") or ""))[0][:200]}
    if name == "search":
        data["query"] = _mask(str(rec.get("query") or ""))[0][:200]
    if name in ("gate_triggered", "blocked"):
        data["reason"] = _mask(str(rec.get("reason") or ""))[0][:200]
    if name == "verify":
        data["citations"] = rec.get("citations", [])
        data["checks"] = [s for s in rec.get("checks", []) if s.startswith(("refs:", "dangling_stripped:"))]
    job.emit("event", event=name, data=data)


def _commit(job, pii_types, verdict, result):
    job.engine_status = result.status
    job.trace_id = result.trace_id
    if not (verdict and verdict.blocked):
        answer, _ = _mask(result.answer)
        result.answer, rule = _finalize_answer(job.question, answer, cfg().safety.warn_suffix, verdict)
        if rule.startswith(("safety.leak", "safety.garble")):
            result.status, result.gate, result.gate_reason = "blocked", rule, "内容安全拦截"
            result.citations = []
    meta = dict(_meta(result, pii_types), gate=result.gate, job_id=job.job_id, request_id=job.request_id,
                engine_status=job.engine_status, degraded=result.status == "degraded")
    public = result.to_dict()
    public.pop("trace_path", None)
    # The cancel/commit race has exactly one winner. Both messages share the same SQLite transaction.
    with job.lock:
        checkpoint()
        cited = len({c.article_id for c in result.citations}) if result.status == "passed" else 0
        evidence = job.snapshot()["evidence"]
        if evidence is not None:
            evidence["cited"] = cited
        meta["evidence_stats"] = public["evidence_stats"] = evidence
        message_id = store().append_pair(job.session_id, job.question, result.answer, public["citations"], meta)
        job.message_id = message_id
        job.answer_status = result.status
        job.cited = cited
        job.result = dict(public, session_id=job.session_id, message_id=message_id, job_id=job.job_id)
        job.emit("result", data=job.result)
        job.ended_at = time.time()
        job.status = "completed"


def _generate(job, history):
    engine = make_engine("auto")
    checkpoint()
    try:
        return engine.run(job.question, session_id=job.session_id, history=history,
                          on_event=lambda rec: _progress(job, rec))
    except ServiceDegraded:
        checkpoint()
        return _degraded_traced(job.question, job.session_id)


def _process_job(job, pii_types, verdict):
    checkpoint()
    if verdict and verdict.blocked:
        result = _blocked_traced(job.question, verdict.message, verdict.rule, job.session_id)
        _commit(job, pii_types, verdict, result)
        return
    guard = cfg().guard
    sem = semaphore() if guard.enabled else None
    if sem is not None and not sem.acquire(timeout=guard.acquire_timeout_s):
        job.failure("busy", "系统繁忙，请稍后再试")
        return
    try:
        checkpoint()
        history = _mask_history(store().history(job.session_id, max_turns=_history_turns()))
        if guard.enabled:
            with _jobs.lock:
                checkpoint()
                if _quota_block(job.owner):
                    job.failure("quota", "今日额度已用完，请明天再试")
                    return
                _bump_usage(job.owner, requests=1)
        with job.lock:
            checkpoint()
            job.status = "running"
            job.updated_at = time.time()
        try:
            result = _generate(job, history)
            job.tokens = max(job.tokens, result.tokens)
        finally:
            if guard.enabled and job.tokens:
                _bump_usage(job.owner, tokens=job.tokens)
        _commit(job, pii_types, verdict, result)
    finally:
        if sem is not None:
            sem.release()


def _work(job, pii_types, verdict):
    try:
        with active_job(job):
            _process_job(job, pii_types, verdict)
    except Cancelled:
        job.failure("cancelled", "已停止生成")
    except Exception:
        # Errors can contain transport URLs or raw prompts. Only expose a stable reason.
        job.failure()


def _owner_job(job_id, request):
    owner = require_owner(request)
    with _jobs.lock:
        _jobs.sweep()
        job = _jobs.jobs.get(job_id)
        if not job or job.owner != owner or not store().owns(job.session_id, owner, personal_only=True):
            raise HTTPException(404, "任务不存在或已过期")
        return job


def _private(response: Response):
    response.headers["Cache-Control"] = "no-store"


@router.post("/chat/jobs", status_code=202, dependencies=[Depends(_private)])
def create_job(req: JobRequest, request: Request):
    owner = require_owner(request)
    rid = str(req.request_id)
    if not req.question.strip():
        raise HTTPException(400, "请填写问题")
    if len(req.question) > 50000:
        raise HTTPException(413, "提问内容过长")
    signature = hashlib.sha256(json.dumps([req.session_id or "", req.question]).encode()).hexdigest()
    with _jobs.lock:
        _jobs.sweep()
        previous = next((j for j in _jobs.jobs.values() if j.owner == owner and j.request_id == rid), None)
        if previous:
            if previous.fingerprint != signature:
                raise HTTPException(409, "请求编号已用于另一条提问")
            if not store().owns(previous.session_id, owner, personal_only=True):
                raise HTTPException(404, "会话不存在")
            return previous.snapshot()
        if (owner, rid) in _jobs.expired:
            raise HTTPException(410, "任务已过期，请先查看会话记录")
        if req.session_id:
            if not store().owns(req.session_id, owner, personal_only=True):
                raise HTTPException(404, "会话不存在")
            if _jobs.running(req.session_id):
                raise HTTPException(409, "该会话仍有任务正在执行")
        if _rate_block(owner, _ip(request)):
            raise HTTPException(429, "请求过于频繁，请稍后再试", headers={"Retry-After": "20"})
        quota = _quota_block(owner)
        if quota:
            raise HTTPException(429, "今日额度已用完", headers={"Retry-After": str(quota[1])})
        if not _jobs.reserve_slot():
            raise HTTPException(503, "系统繁忙，请稍后再试")
        verdict = _safety_in(req.question)
        text, pii_types = _mask(req.question)
        if verdict and verdict.blocked:
            _audit_block(request, owner, verdict.rule, verdict.matched)
        sid = _resolve_session(req.session_id, text, owner)
        job = Job(owner, rid, signature, sid, text)
        _jobs.jobs[job.job_id] = job
        try:
            threading.Thread(target=_work, args=(job, pii_types, verdict), daemon=True).start()
        except RuntimeError:
            job.failure("busy", "系统繁忙，请稍后再试")
        return job.snapshot()


@router.get("/chat/jobs/{job_id}", dependencies=[Depends(_private)])
def job_status(job_id: str, request: Request):
    return _owner_job(job_id, request).snapshot(include_result=True)


@router.get("/chat/jobs/{job_id}/events")
def job_events(job_id: str, request: Request, after: int = Query(0, ge=0)):
    job = _owner_job(job_id, request)
    last = request.headers.get("last-event-id", "0")
    if not last.isascii() or not last.isdigit() or len(last) > 10:
        raise HTTPException(400, "进度位置无效")
    cursor = max(after, int(last))
    if cursor > len(job.events):
        raise HTTPException(409, "进度位置超出范围")
    return StreamingResponse(job.stream(cursor), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.post("/chat/jobs/{job_id}/cancel", dependencies=[Depends(_private)])
def cancel_job(job_id: str, request: Request):
    return _owner_job(job_id, request).cancel()


@router.post("/chat/jobs/{job_id}/ack", dependencies=[Depends(_private)])
def acknowledge_job(job_id: str, request: Request):
    job = _owner_job(job_id, request)
    with job.lock:
        if job.status != "completed":
            raise HTTPException(409, "尚无可确认的答复")
        if job.ack_at is None:
            job.ack_at = job.updated_at = time.time()
        return job.snapshot()


@router.get("/monitor/deliveries", dependencies=[Depends(require_permission("monitor.read")), Depends(_private)])
def deliveries(limit: int = Query(50, ge=1, le=128)):
    with _jobs.lock:
        _jobs.sweep()
        recent = list(reversed(_jobs.jobs.values()))
    return dict(total=len(recent), items=[j.snapshot() for j in recent[:limit]], ttl_s=_jobs.ttl)


@router.get("/chat/session")
def chat_session(session_id: str, request: Request) -> dict:
    owner = require_owner(request)
    if not store().owns(session_id, owner, personal_only=True):
        raise HTTPException(404, "会话不存在")
    return {"session_id": session_id, "messages": store().messages(session_id)}


@router.get("/chat/sessions")
def chat_sessions(request: Request, limit: int = 30) -> dict:
    owner = require_owner(request)
    rows = store().recent(limit, owner_id=owner)
    return {"sessions": [{key: value for key, value in row.items() if key != "owner_id"} for row in rows]}


@router.delete("/chat/session")
def chat_delete_session(session_id: str, request: Request) -> dict:
    """删会话。越权与不存在统一 404，不泄露会话是否存在。"""
    owner = require_owner(request)
    if not store().owns(session_id, owner, personal_only=True):
        raise HTTPException(404, "会话不存在")
    with _jobs.lock:
        if _jobs.running(session_id):
            raise HTTPException(409, "请先停止该会话中的任务")
        store().delete(session_id)
        for job in list(_jobs.jobs.values()):
            if job.session_id == session_id:
                _jobs.remove(job)
    return {"ok": True, "session_id": session_id}


class FeedbackReq(BaseModel):
    session_id: str
    message_id: int
    rating: int
    reason: str = ""
    comment: str = ""


@router.post("/chat/feedback")
def submit_feedback(req: FeedbackReq, request: Request) -> dict:
    """对本人会话中的 assistant 消息提交点赞/点踩。

    三重校验：会话归属、消息归属、消息角色。越权与不存在统一 404。
    同一消息重复提交做 upsert（更新评分与理由），不产生第二行。
    """
    owner = require_owner(request)
    if req.rating not in (1, -1):
        raise HTTPException(400, "rating 只能是 1 或 -1")
    if not store().owns(req.session_id, owner, personal_only=True):
        raise HTTPException(404, "会话不存在")
    msg = store().message_belongs(req.message_id, req.session_id)
    if not msg or msg["role"] != "assistant":
        raise HTTPException(404, "消息不存在")
    try:
        fid = store().add_feedback(
            session_id=req.session_id,
            message_id=req.message_id,
            owner_id=owner,
            rating=req.rating,
            reason=req.reason,
            comment=req.comment,
        )
    except LookupError as exc:
        raise HTTPException(404, "消息不存在") from exc
    return {"id": fid, "ok": True}
