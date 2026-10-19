"""管理端接口：语料浏览、检索调试、评测、轨迹、配置。

设计约束：
  - 单体本地运行，不加鉴权；所有写操作（改配置）默认只作用于进程内存。
  - 评测与问答都复用同一个 Engine，避免「管理台看到的」和「命令行跑的」是两套逻辑。
"""
from __future__ import annotations

import copy
import json
import queue
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..config import Config, load_config
from ..chat.store import ChatStore
from ..corpus.db import connect as db_connect
from ..corpus.db import stats as db_stats
from ..eval import run_eval
from ..loop.driver import FakeDriver, build_driver
from ..loop.engine import Engine
from ..retrieval.hybrid import Retriever
from ..retrieval.understanding import analyze

ROOT = Path(__file__).resolve().parent.parent.parent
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

_state: dict[str, Any] = {"cfg": load_config(), "retriever": None}
_lock = threading.Lock()
_store = ChatStore(ROOT / "data" / "sessions.db")


def _cfg() -> Config:
    return _state["cfg"]


def _retriever() -> Retriever:
    if _state["retriever"] is None:
        _state["retriever"] = Retriever(_cfg())
    return _state["retriever"]


def _reset_retriever() -> None:
    _state["retriever"] = None


def _make_engine(mode: str | None = None, overrides: dict | None = None) -> Engine:
    cfg = copy.deepcopy(_cfg())
    if overrides:
        for k, v in overrides.items():
            section, _, field = k.partition(".")
            if field and hasattr(cfg, section):
                setattr(getattr(cfg, section), field, v)
    if mode and mode != "auto":
        cfg.llm.provider = "fake"
        cfg.llm.fake_mode = mode  # type: ignore[attr-defined]
        driver = FakeDriver(mode=mode)
    else:
        driver = build_driver(cfg)
    return Engine(cfg, retriever=_retriever(), driver=driver)


# ---------------- 基础信息 ----------------

@router.get("/health")
def health() -> dict:
    cfg = _cfg()
    return {
        "ok": True,
        "index_exists": cfg.index_path.exists(),
        "provider": cfg.llm.provider,
        "model": cfg.llm.model,
        "articles": len(_retriever().articles) if cfg.index_path.exists() else 0,
    }


@router.get("/scenarios")
def scenarios() -> list[dict]:
    return SCENARIOS


@router.get("/stats")
def stats() -> dict:
    cfg = _cfg()
    if not cfg.db_path.exists():
        raise HTTPException(404, "语料库不存在，请先执行 python -m app.cli ingest")
    s = db_stats(cfg.db_path)
    s["index"] = {
        "dir": str(cfg.corpus.index_dir),
        "db_size_kb": round(cfg.db_path.stat().st_size / 1024, 1),
        "bm25_size_kb": round(cfg.bm25_path.stat().st_size / 1024, 1) if cfg.bm25_path.exists() else 0,
        "vector_enabled": cfg.retrieval.vector_enabled,
        "rerank_enabled": cfg.retrieval.rerank_enabled,
    }
    s["provider"] = {"provider": cfg.llm.provider, "model": cfg.llm.model}
    return s


@router.get("/parts")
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

@router.get("/articles")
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
        where.append("(text LIKE ? OR article_no_cn LIKE ? OR id LIKE ?)")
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
            d = dict(r)
            d["snippet"] = d["text"][:120].replace("\n", " ")
            d.pop("text")
            items.append(d)
        return {"total": total, "page": page, "size": size, "items": items}
    finally:
        conn.close()


@router.get("/article")
def get_article(id: str) -> dict:
    cfg = _cfg()
    conn = db_connect(cfg.db_path)
    try:
        row = conn.execute("SELECT * FROM articles WHERE id = ?", (id,)).fetchone()
        if not row:
            raise HTTPException(404, "条文不存在")
        return dict(row)
    finally:
        conn.close()


# ---------------- 检索调试 ----------------

class RetrievalReq(BaseModel):
    query: str
    top_k: int | None = None


@router.post("/retrieval")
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


@router.post("/ask")
def ask(req: AskReq) -> dict:
    with _lock:
        res = _make_engine(req.mode, req.overrides).run(req.question)
    return res.to_dict()


@router.get("/ask/stream")
def ask_stream(question: str, mode: str = "auto") -> StreamingResponse:
    def gen():
        q: queue.Queue = queue.Queue()

        def sink(rec: dict) -> None:
            if rec.get("event") in {
                "intent", "decision", "search", "evidence_delta", "verify", "gate_triggered", "blocked"
            }:
                q.put({"type": "event", "event": rec.get("event"), "data": rec})

        def work() -> None:
            try:
                with _lock:
                    res = _make_engine(mode).run(question, on_event=sink)
                q.put({"type": "result", "data": res.to_dict()})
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


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


# ---------------- 用户端多轮问答 ----------------

class ChatReq(BaseModel):
    question: str
    session_id: str | None = None
    mode: str = "auto"


def _resolve_session(sid: str | None, question: str) -> str:
    if sid and _store.exists(sid):
        return sid
    return _store.create(title=question)


@router.post("/chat")
def chat(req: ChatReq) -> dict:
    sid = _resolve_session(req.session_id, req.question)
    history = _store.history(sid, max_turns=5)
    _store.append(sid, "user", req.question)
    with _lock:
        res = _make_engine(req.mode).run(req.question, session_id=sid, history=history)
    _store.append(
        sid,
        "assistant",
        res.answer,
        [c.to_dict() for c in res.citations],
        {"status": res.status, "rounds": res.rounds, "tokens": res.tokens, "checks": res.checks},
    )
    return {"session_id": sid, "result": res.to_dict()}


@router.get("/chat/stream")
def chat_stream(question: str, session_id: str = "", mode: str = "auto") -> StreamingResponse:
    sid = _resolve_session(session_id or None, question)
    history = _store.history(sid, max_turns=5)
    _store.append(sid, "user", question)

    def gen():
        q: queue.Queue = queue.Queue()

        def sink(rec: dict) -> None:
            if rec.get("event") in {
                "intent", "decision", "search", "evidence_delta", "verify", "gate_triggered", "blocked"
            }:
                q.put({"type": "event", "event": rec.get("event"), "data": rec})

        def work() -> None:
            try:
                with _lock:
                    res = _make_engine(mode).run(question, session_id=sid, history=history, on_event=sink)
                _store.append(
                    sid,
                    "assistant",
                    res.answer,
                    [c.to_dict() for c in res.citations],
                    {"status": res.status, "rounds": res.rounds, "tokens": res.tokens, "checks": res.checks},
                )
                q.put({"type": "result", "data": {**res.to_dict(), "session_id": sid}})
            except Exception as e:  # noqa: BLE001
                q.put({"type": "error", "message": str(e)})
            finally:
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        yield _sse({"type": "start", "session_id": sid})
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


@router.get("/chat/session")
def chat_session(session_id: str) -> dict:
    if not _store.exists(session_id):
        raise HTTPException(404, "会话不存在")
    return {"session_id": session_id, "messages": _store.messages(session_id)}


@router.get("/chat/sessions")
def chat_sessions(limit: int = 30) -> dict:
    return {"sessions": _store.recent(limit)}


# ---------------- 评测 ----------------

@router.get("/eval/questions")
def eval_questions() -> dict:
    path = ROOT / "data" / "eval" / "questions.jsonl"
    if not path.exists():
        return {"items": [], "count": 0}
    items = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    return {"items": items, "count": len(items)}


@router.get("/eval/run")
def eval_run(mode: str = "normal") -> StreamingResponse:
    def gen():
        q: queue.Queue = queue.Queue()

        def progress(row: dict) -> None:
            q.put({"type": "row", "data": row})

        def work() -> None:
            try:
                with _lock:
                    summary = run_eval(_cfg(), mode, on_row=progress, engine_factory=_make_engine)
                q.put({"type": "summary", "data": summary})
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


# ---------------- 轨迹 ----------------

@router.get("/traces")
def traces(limit: int = 50) -> dict:
    path = ROOT / "logs" / "traces.jsonl"
    if not path.exists():
        return {"sessions": []}
    sessions: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        sid = rec.get("session", "")
        s = sessions.setdefault(
            sid, {"session": sid, "started": rec.get("ts", 0), "question": "", "status": "", "events": 0, "rounds": 0}
        )
        s["events"] += 1
        s["last_ts"] = rec.get("ts", 0)
        if rec.get("event") == "start":
            s["question"] = rec.get("question", "")
        if rec.get("event") == "final":
            s["status"] = rec.get("status", "")
            s["rounds"] = rec.get("rounds", 0)
    items = sorted(sessions.values(), key=lambda x: x.get("last_ts", 0), reverse=True)[:limit]
    return {"sessions": items}


@router.get("/trace")
def trace(session: str) -> dict:
    path = ROOT / "logs" / "traces.jsonl"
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


def _public_cfg(cfg: Config) -> dict:
    d = asdict(cfg)
    d["llm"].pop("api_key", None)
    return {k: v for k, v in d.items() if k in _PUBLIC_KEYS | {"corpus", "llm"}}


class ConfigPatch(BaseModel):
    patch: dict
    persist: bool = False


@router.get("/config")
def get_config() -> dict:
    return _public_cfg(_cfg())


@router.put("/config")
def put_config(body: ConfigPatch) -> dict:
    cfg = _cfg()
    applied = {}
    for key, value in body.patch.items():
        section, _, field = key.partition(".")
        if not field or section not in _PUBLIC_KEYS:
            continue
        target = getattr(cfg, section)
        if not hasattr(target, field):
            continue
        setattr(target, field, value)
        applied[key] = value
    if body.persist:
        data = asdict(cfg)
        data["llm"].pop("api_key", None)
        (ROOT / "config.yaml").write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
    if any(k.startswith("retrieval.") for k in applied):
        _reset_retriever()
    return {"applied": applied, "persisted": body.persist}


@router.post("/reload")
def reload_index() -> dict:
    _reset_retriever()
    return {"ok": True, "articles": len(_retriever().articles)}
