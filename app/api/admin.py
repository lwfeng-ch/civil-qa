"""管理端接口：语料浏览、检索调试、评测、轨迹、配置。全部要求管理员身份。"""
from __future__ import annotations

import json
import os
import queue
import sqlite3
import threading
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..auth.deps import auth_store, permissions_of, require_permission
from ..config import Config
from ..corpus.db import article_record, connect as db_connect
from ..corpus.db import stats as db_stats
from ..eval import run_eval
from ..eval_store import Problem
from ..quality_feedback import Regression, attach_results, build_regression, normalize
from ..guard import ServiceDegraded
from ..loop.trace import trace_path_for
from ..retrieval.understanding import analyze
from ..security.pii import mask
from .runtime import cfg as _cfg
from .runtime import config_lock as _config_lock
from .runtime import corpus_coverage as _corpus_coverage
from .runtime import loaded_retriever as _loaded_retriever
from .runtime import make_engine as _make_engine
from .runtime import reset_retriever as _reset_retriever
from .runtime import retriever as _retriever
from .runtime import run_lock as _lock
from .runtime import sse as _sse
from .runtime import store as _store

ROOT = Path(__file__).resolve().parent.parent.parent
# 刻意**不**在 router 级挂 `require_admin`：那会把 17 个端点全部锁成 role=="admin"，
# 于是 auditor 这种「只读追溯」角色虽然被授予了 admin.dashboard / admin.traces /
# admin.corpus / admin.config.read，却一个控制台端点都打不开（P-1，2026-12-13 实测）。
# 改为逐端点 require_permission，权限点即事实源；admin 角色恒有全量权限点，
# 因此对管理员的可见行为与改动前逐位一致。
router = APIRouter(prefix="/api", tags=["admin"])

SCENARIOS = [
    {"mode": "auto", "label": "真实模型", "desc": "使用 config.yaml 中配置的模型端点"},
    {"mode": "normal", "label": "正常作答", "desc": "先提交检索计划，再基于证据交卷"},
    {"mode": "no_answer", "label": "违规拒答", "desc": "未检索就声称无法回答，应被打回"},
    {"mode": "fabricate", "label": "编造条号", "desc": "引用不存在的条文，应被 L2 锚定拦截"},
    {"mode": "dangling", "label": "悬空引用", "desc": "引用真实存在但不在证据池的条文"},
    {"mode": "repealed", "label": "引用废止法", "desc": "引用《合同法》，应被时效守卫拦截"},
    {"mode": "loop", "label": "重复检索", "desc": "反复执行等价动作，应触发 DOOM 门控"},
    {"mode": "protocol_error", "label": "协议违规", "desc": "输出非 JSON，应被协议层纠偏"},
    {"mode": "smalltalk", "label": "寒暄直答", "desc": "不检索直接作答，应触发直答豁免"},
]


# ---------------- 基础信息 ----------------

@router.get("/scenarios", dependencies=[Depends(require_permission("admin.bench"))])
def scenarios() -> list[dict]:
    return SCENARIOS


@router.get("/stats", dependencies=[Depends(require_permission("admin.dashboard"))])
def stats() -> dict:
    """数据库收录与检索配置，另附已加载条文的 corpus_coverage 和逐法缺口 gaps。"""
    cfg = _cfg()
    if not cfg.db_path.exists():
        raise HTTPException(404, "语料库不存在，请先执行 python -m app.cli ingest")
    s = db_stats(cfg.db_path)
    try:
        instance = _loaded_retriever() if cfg.index_path.exists() else None
        s["corpus_coverage"] = _corpus_coverage(cfg.corpus, instance.articles if instance is not None else None)
    except Exception:  # noqa: BLE001 快照不可核实时保留数据库统计
        s["corpus_coverage"] = {"status": "unknown"}
    s["index"] = {
        "dir": str(cfg.corpus.index_dir),
        "db_size_kb": round(cfg.db_path.stat().st_size / 1024, 1),
        "bm25_size_kb": round(cfg.bm25_path.stat().st_size / 1024, 1) if cfg.bm25_path.exists() else 0,
        "vector_enabled": cfg.retrieval.vector_enabled,
        "rerank_enabled": cfg.retrieval.rerank_enabled,
    }
    s["provider"] = {"provider": cfg.llm.provider, "model": cfg.llm.model}
    return s


@router.get("/parts", dependencies=[Depends(require_permission("admin.corpus"))])
def parts() -> list[dict]:
    cfg = _cfg()
    if not cfg.db_path.exists():
        return []
    conn = db_connect(cfg.db_path)
    try:
        rows = conn.execute(
            "SELECT part, COUNT(*) c FROM articles GROUP BY part ORDER BY MIN(article_no)"
        ).fetchall()
        return [{"name": r["part"], "count": r["c"]} for r in rows]
    finally:
        conn.close()


# ---------------- 语料浏览 ----------------

@router.get("/articles", dependencies=[Depends(require_permission("admin.corpus"))])
def list_articles(
    q: str = "",
    part: str = "",
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> dict:
    cfg = _cfg()
    if not cfg.db_path.exists():
        raise HTTPException(404, "语料库不存在")
    where, params = ["1=1"], []
    if q.strip():
        where.append("(article_body(text) LIKE ? OR article_no_cn LIKE ? OR id LIKE ?)")
        like = f"%{q.strip()}%"
        params += [like, like, like]
    if part:
        where.append("part = ?")
        params.append(part)
    clause = " AND ".join(where)
    conn = db_connect(cfg.db_path)
    try:
        total = conn.execute(f"SELECT COUNT(*) c FROM articles WHERE {clause}", params).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT id, law, law_abbr, article_no, article_no_cn, part, chapter, section,
                       text, char_len, status
                FROM articles WHERE {clause}
                ORDER BY article_no LIMIT ? OFFSET ?""",
            params + [size, (page - 1) * size],
        ).fetchall()
        items = []
        for r in rows:
            d = article_record(r)
            d["snippet"] = d["text"][:120].replace("\n", " ")
            d.pop("text")
            items.append(d)
        return {"total": total, "page": page, "size": size, "items": items}
    finally:
        conn.close()


# ---------------- 检索调试 ----------------

class RetrievalReq(BaseModel):
    query: str
    top_k: int | None = None


@router.post("/retrieval", dependencies=[Depends(require_permission("admin.retrieval"))])
def retrieval(req: RetrievalReq) -> dict:
    intent = analyze(req.query)
    diag = _retriever().diagnose(req.query, intent)
    if req.top_k:
        diag["hits"] = diag["hits"][: req.top_k]
    for h in diag["hits"]:
        art = _retriever().get(h["id"])
        h["text"] = art.text if art else ""
    return diag


# ---------------- 问答 ----------------

class AskReq(BaseModel):
    question: str
    mode: str = "auto"
    overrides: dict = Field(default_factory=dict)


def _safety_in(text: str):
    """交互式问答的输入护栏。评测入口 eval_run 故意不经过这里。"""
    s = _cfg().safety
    if not s.enabled or not s.input_block:
        return None
    from ..safety.guardrails import check_input

    return check_input(text, max_chars=s.max_question_chars)


def _blocked_dict(message: str, rule: str) -> dict:
    from ..loop.engine import RunResult

    return RunResult(
        status="blocked", answer=message, gate=rule, gate_reason="内容安全拦截"
    ).to_dict()


@router.post("/ask", dependencies=[Depends(require_permission("admin.bench"))])
def ask(req: AskReq, request: Request) -> dict:
    if any(key.partition(".")[0] in {"llm", "nvidia"} for key in req.overrides):
        raise HTTPException(403, "请通过模型设置管理服务配置。")
    question = req.question
    if _cfg().security.mask_pii:
        question = mask(question)[0]
    v = _safety_in(question)
    if v is not None and v.blocked:
        # 评测集是受控数据，故 eval_run 不接护栏；交互式问答要接，避免把拒答话术喂给模型
        return _blocked_dict(v.message, v.rule)
    try:
        with _lock:
            res = _make_engine(req.mode, req.overrides).run(question)
    except ServiceDegraded:
        raise HTTPException(
            503, "模型服务已熔断，请稍后重试", headers={"Retry-After": "60"}
        ) from None
    return res.to_dict()


@router.get("/ask/stream", dependencies=[Depends(require_permission("admin.bench"))])
def ask_stream(question: str, mode: str = "auto") -> StreamingResponse:
    if _cfg().security.mask_pii:
        question = mask(question)[0]

    v = _safety_in(question)
    if v is not None and v.blocked:
        def gen_blocked():
            yield _sse({"type": "result", "data": _blocked_dict(v.message, v.rule)})
            yield "event: done\ndata: {}\n\n"

        return StreamingResponse(
            gen_blocked(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def gen():
        q: queue.Queue = queue.Queue()

        def sink(rec: dict) -> None:
            if rec.get("event") in {
                "start", "intent", "decision", "search", "evidence_delta", "verify",
                "gate_triggered", "blocked", "nudge",
            }:
                q.put({"type": "event", "event": rec.get("event"), "data": rec})

        def work() -> None:
            try:
                with _lock:
                    res = _make_engine(mode).run(question, on_event=sink)
                q.put({"type": "result", "data": res.to_dict()})
            except ServiceDegraded:
                q.put({"type": "error", "code": "llm_breaker", "message": "模型服务已熔断"})
            except Exception as e:  # noqa: BLE001
                q.put({"type": "error", "message": str(e)})
            finally:
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        yield _sse({"type": "start"})
        while True:
            try:
                item = q.get(timeout=15)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if item is None:
                break
            yield _sse(item)
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------- 评测 ----------------

@router.get("/eval/questions", dependencies=[Depends(require_permission("admin.eval"))])
def eval_questions() -> dict:
    path = ROOT / "data" / "eval" / "questions.jsonl"
    if not path.exists():
        return {"items": [], "count": 0}
    items = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    return {"items": items, "count": len(items)}


@router.get("/eval/run", dependencies=[Depends(require_permission("admin.eval"))])
def eval_run(mode: str = "normal") -> StreamingResponse:
    def gen():
        q: queue.Queue = queue.Queue()

        def progress(row: dict) -> None:
            q.put({"type": "row", "data": row})

        def work() -> None:
            from ..eval_worker import EVAL_LOCK, execution_config
            from ..guard import BreakerDriver, breaker
            from ..loop.driver import FakeDriver, build_driver
            from ..loop.engine import Engine
            from .evaluation import service

            acquired = False
            try:
                workbench = service()
                workbench.recover()
                acquired = EVAL_LOCK.acquire(False)
                if not acquired or workbench.closing.is_set():
                    q.put({"type": "error", "code": "busy", "message": "评测服务忙碌"})
                    return

                def checked_engine(selected):
                    selected = selected or "auto"
                    with _config_lock():
                        cfg, _ = execution_config(selected)
                        driver = build_driver(cfg) if selected == "auto" else FakeDriver(mode=selected)
                        if selected == "auto" and cfg.guard.enabled:
                            driver = BreakerDriver(driver, breaker())
                        return Engine(cfg, retriever=_retriever(), driver=driver)

                with _lock:
                    summary = run_eval(_cfg(), mode, on_row=progress, engine_factory=checked_engine)
                q.put({"type": "summary", "data": summary})
            except ServiceDegraded:
                q.put({"type": "error", "code": "llm_breaker", "message": "模型服务已熔断"})
            except Exception:  # noqa: BLE001
                q.put({"type": "error", "message": "评测失败，请检查模型绑定或运行环境"})
            finally:
                if acquired:
                    EVAL_LOCK.release()
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        yield _sse({"type": "start"})
        while True:
            try:
                item = q.get(timeout=15)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if item is None:
                break
            yield _sse(item)
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------- 轨迹 ----------------

def _chat_trace_path() -> Path:
    # 与 Engine、FixedPipeline 写入端共用目录，避免演示实例读到正式提问。
    return trace_path_for(os.getenv("CIVIL_QA_TRACE_DIR") or ROOT / "logs", "chat")


@router.get("/traces", dependencies=[Depends(require_permission("admin.traces"))])
def traces(limit: int = 50) -> dict:
    path = _chat_trace_path()
    if not path.exists():
        return {"sessions": []}
    sessions: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        sid = rec.get("session")
        if not isinstance(sid, str) or not sid:
            continue
        # ts restarts for each turn. Moving the current session to the tail preserves file order.
        s = sessions.pop(sid, None)
        if s is None:
            s = dict(session=sid, started=rec.get("ts", 0), question="", status="", events=0, rounds=0, turns=0)
        sessions[sid] = s
        s["events"] += 1
        s["last_ts"] = rec.get("ts", 0)
        if rec.get("event") == "start":
            s["question"] = rec.get("question", "")
            s["turns"] += 1
            s.update(rounds=0, status="incomplete")
        if rec.get("event") == "blocked":
            s["status"] = "blocked"
        if rec.get("event") == "final":
            s["status"] = rec.get("status", "")
            s["rounds"] = rec.get("rounds", 0)
    items = list(reversed(sessions.values()))[:max(0, limit)]
    return {"sessions": items}


@router.get("/trace", dependencies=[Depends(require_permission("admin.traces"))])
def trace(session: str) -> dict:
    path = _chat_trace_path()
    events = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("session") == session:
                events.append(rec)
    if not events:
        raise HTTPException(404, "轨迹不存在")
    return {"session": session, "events": events}


# ---------------- 配置 ----------------

_PUBLIC_KEYS = {"loop", "retrieval", "verify"}

#: `llm` 段单独处理：它需要**可写**（页面要能切换模型与上下文窗口），但绝不能让
#: 前端整段放开——尤其 `api_key` 必须永远不可写、不可读。
#:
#: 为什么不用「把 llm 加进 _PUBLIC_KEYS」：那样等于整段白名单，
#: 虽然 `persist` 分支会剔除 api_key，但**内存态**已经被改过了（一次 PUT 就能改掉
#: 运行中进程的密钥）。所以这里做字段级白名单，api_key 根本不在允许集合里。
_LLM_WRITABLE = {
    "provider",
    "api_style",
    "base_url",
    "model",
    "temperature",
    "top_p",
    "context_window",
    "max_tokens",
    "max_tokens_cap",
    "timeout_s",
}

#: 允许写的段 → 允许写的字段。`None` 表示整段允许（沿用历史行为）。
_WRITABLE: dict[str, set[str] | None] = {
    "loop": None,
    "retrieval": None,
    "verify": None,
    "llm": _LLM_WRITABLE,
}


def _writable(section: str, field: str) -> bool:
    if section not in _WRITABLE:
        return False
    allowed = _WRITABLE[section]
    if allowed is None:
        return True
    return field in allowed


def _public_cfg(cfg: Config) -> dict:
    d = asdict(cfg)
    d["llm"].pop("api_key", None)
    return {k: v for k, v in d.items() if k in _PUBLIC_KEYS | {"corpus", "llm"}}


class ConfigPatch(BaseModel):
    patch: dict
    persist: bool = False


@router.get("/config", dependencies=[Depends(require_permission("admin.config.read"))])
def get_config() -> dict:
    return _public_cfg(_cfg())


@router.put("/config", dependencies=[Depends(require_permission("admin.config.write"))])
def put_config(body: ConfigPatch, request: Request) -> dict:
    from ..loop import providers as _providers

    if body.persist and os.getenv("CIVIL_QA_LOCAL_DEMO") == "1":
        raise HTTPException(409, "演示环境使用独立数据，不能写回项目配置。请取消勾选持久化。")

    # 配置热更新与 make_engine 的配置快照共用同一把锁：避免并发请求看到半更新配置。
    with _config_lock():
        cfg = _cfg()
        if any(key.startswith("llm.") and key[4:] in _LLM_WRITABLE for key in body.patch):
            if "admin.models" not in permissions_of(request.state.user):
                raise HTTPException(403, "模型配置需要模型管理权限。")
            # Validate the full destination before applying any fields, independent of input order.
            if {"llm.model", "llm.base_url", "llm.api_style", "llm.provider"} & body.patch.keys():
                target_url = body.patch.get("llm.base_url", cfg.llm.base_url)
                if not isinstance(target_url, str) or not target_url.startswith("https://"):
                    raise HTTPException(400, "模型地址必须使用 HTTPS。")
                target_style = body.patch.get("llm.api_style", cfg.llm.api_style)
                name = body.patch.get("llm.model", cfg.llm.model)
                if not isinstance(name, str) or not name.strip() or target_style not in ("openai", "gemini"):
                    raise HTTPException(400, "请检查模型名称和接口类型。")
                if cfg.llm.api_key and (target_url.rstrip("/") != cfg.llm.base_url.rstrip("/")
                                        or target_style != cfg.llm.api_style):
                    raise HTTPException(403, "已有服务密钥，请先在服务端配置目标提供商的凭据。")
                preset = _providers.by_model(name)
                if preset and (target_url.rstrip("/") != preset.base_url.rstrip("/") or target_style != preset.api_style):
                    raise HTTPException(400, "请按模型目录选择匹配的地址和接口类型。")
            if "llm.context_window" in body.patch:
                err = _providers.validate_context_window(
                    body.patch["llm.context_window"], str(body.patch.get("llm.model", cfg.llm.model)),
                    api_style=str(body.patch.get("llm.api_style", cfg.llm.api_style)),
                    base_url=str(body.patch.get("llm.base_url", cfg.llm.base_url)),
                )
                if err:
                    raise HTTPException(400, err)
        # before 采集要容忍非法 key：patch 里可能有前端拼错或不该暴露的段；
        # 只采集允许写的段，避免把 llm.api_key 之类的密钥写进审计
        before = {
            k: getattr(getattr(cfg, k.split(".")[0], None), k.split(".")[1])
            for k in body.patch
            if "." in k
            and _writable(k.split(".")[0], k.split(".")[1])
            and hasattr(getattr(cfg, k.split(".")[0], None), k.split(".")[1])
        }
        applied = {}
        rejected: list[str] = []
        for key, value in body.patch.items():
            section, _, field = key.partition(".")
            if not field or section not in _WRITABLE:
                rejected.append(key)
                continue
            if not _writable(section, field):
                # 典型是 llm.api_key：明确拒绝并记录，不静默忽略（静默忽略会让人以为生效了）
                rejected.append(key)
                continue
            target = getattr(cfg, section, None)
            if target is None or not hasattr(target, field):
                rejected.append(key)
                continue
            try:
                setattr(target, field, value)
            except (TypeError, ValueError) as e:
                raise HTTPException(400, f"{key} 赋值失败：{e}") from e
            applied[key] = value
        if body.persist:
            data = asdict(cfg)
            data["llm"].pop("api_key", None)
            # 同 llm：密钥只允许来自环境变量，绝不写回 config.yaml
            if isinstance(data.get("nvidia"), dict):
                data["nvidia"].pop("api_key", None)
            # bootstrap 密码同理：只在环境变量里，不落盘
            if isinstance(data.get("auth"), dict):
                data["auth"].pop("bootstrap_password", None)
            (ROOT / "config.yaml").write_text(
                yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
            )
        if any(k.startswith("retrieval.") for k in applied):
            _reset_retriever()
    auth_store().audit(
        "config.update",
        actor=f"u:{request.state.user['id']}",
        role=request.state.user["role"],
        target="config.yaml" if body.persist else "memory",
        before=json.dumps(before, ensure_ascii=False, default=str),
        after=json.dumps(applied, ensure_ascii=False, default=str),
        ip=request.client.host if request.client else "",
        result="ok",
    )
    return {"applied": applied, "persisted": body.persist, "rejected": rejected}


@router.post("/reload", dependencies=[Depends(require_permission("admin.config.write"))])
def reload_index(request: Request) -> dict:
    _reset_retriever()
    auth_store().audit(
        "index.reload", actor=f"u:{request.state.user['id']}", role=request.state.user["role"],
        ip=request.client.host if request.client else "", result="ok",
    )
    return {"ok": True, "articles": len(_retriever().articles)}


# ---------------- 反馈运营 ----------------

class FeedbackReview(BaseModel):
    status: str
    revision: int | None = Field(None, ge=1, strict=True)
    review_note: str = Field("", max_length=300)


@router.get("/feedback", dependencies=[Depends(require_permission("admin.feedback"))])
def list_feedback(
    request: Request, response: Response, status: str = Query("open"),
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    feedback_id: int | None = Query(None, ge=1),
) -> dict:
    from .evaluation import service

    if status not in {"all", "open", "accepted", "rejected"}:
        raise HTTPException(400, "未知的反馈状态")
    response.headers["Cache-Control"] = "no-store"
    permissions = permissions_of(request.state.user)
    uid = int(request.state.user["id"]) if "admin.eval" in permissions else None
    page = _store().feedback_page(status, limit, offset, feedback_id, uid)
    if "monitor.read" not in permissions:
        for item in page["items"]:
            item["trace_id"] = None
    if uid is not None and any(item["regression"] for item in page["items"]):
        try:
            attach_results(service().store, uid, page["items"])
        except Problem as exc:
            raise HTTPException(exc.status, exc.detail["message"]) from None
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "评测库暂不可用") from None
    return page


@router.get("/feedback/export", dependencies=[Depends(require_permission("admin.feedback"))])
def export_feedback(limit: int = Query(500, ge=1, le=5000)) -> Response:
    """已采纳反馈导出为 JSONL 评测候选（question / answer / rating / reason）。"""
    rows = _store().feedback_export(limit)
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    return Response(content=body, media_type="application/x-ndjson",
                    headers={"Cache-Control": "no-store", "Content-Disposition": 'attachment; filename="feedback.jsonl"'})


@router.patch("/feedback/{fid}", dependencies=[Depends(require_permission("admin.feedback"))])
def review_feedback(fid: int, body: FeedbackReview, request: Request) -> dict:
    if body.status not in {"accepted", "rejected"}:
        raise HTTPException(400, "status 只能是 accepted 或 rejected")
    try:
        ok = _store().review_feedback(fid, body.status, f"u:{request.state.user['id']}",
                                       revision=body.revision, review_note=body.review_note)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    if not ok:
        raise HTTPException(404, "反馈不存在")
    auth_store().audit(
        "feedback.review",
        actor=f"u:{request.state.user['id']}",
        role=request.state.user["role"],
        target=str(fid),
        after=body.status,
        ip=request.client.host if request.client else "",
        result="ok",
    )
    return {"ok": True}


@router.post("/feedback/{fid}/regression", dependencies=[
    Depends(require_permission("admin.feedback")), Depends(require_permission("admin.eval")),
])
def submit_regression(fid: int, body: Regression, request: Request) -> dict:
    from .evaluation import service

    user = request.state.user
    uid = int(user["id"])
    try:
        uri = Path(_cfg().db_path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as corpus:
            items = normalize(fid, body, corpus)
        result = build_regression(_store(), service().store, uid, fid, body.revision, items)
    except Problem as exc:
        raise HTTPException(exc.status, exc.detail["message"]) from None
    except (sqlite3.Error, OSError):
        raise HTTPException(503, "反馈、法条或评测库暂不可用") from None
    if result["created"]:
        auth_store().audit(
            "feedback.regression", actor=f"u:{uid}", role=user["role"], target=str(fid),
            after=json.dumps(dict(revision=body.revision, set_id=result["set_id"])),
            ip=request.client.host if request.client else "", result="ok",
        )
    return result
