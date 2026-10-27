"""监控平台接口：链路、外部调用、会话、指标。

与 QA 接口共用同一个 FastAPI 进程（同端口启动），因此不存在跨服务鉴权与时钟偏差问题；
数据源只有两个：观测库 data/observability.db（运行事实）与 data/sessions.db（会话事实）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ..chat.store import ChatStore
from ..observe import get_store
from ..observe.store import ObsStore

ROOT = Path(__file__).resolve().parent.parent.parent
router = APIRouter(prefix="/api/monitor", tags=["monitor"])

_sessions = ChatStore(ROOT / "data" / "sessions.db")


def _obs() -> ObsStore:
    store = get_store()
    if store is None:
        raise HTTPException(
            503, "观测层未启用：config.yaml 中 observability.enabled=false 或设置了 CIVIL_QA_OBS=0"
        )
    return store


def _decode(payload: str | None) -> Any:
    if not payload:
        return None
    try:
        return json.loads(payload)
    except (TypeError, json.JSONDecodeError):
        return payload


def _decode_span(span: dict) -> dict:
    out = dict(span)
    out["request"] = _decode(out.get("request"))
    out["response"] = _decode(out.get("response"))
    return out


# ---------------- 状态 ----------------

@router.get("/status")
def obs_status() -> dict:
    store = get_store()
    base = {
        "enabled": store is not None,
        "sessions": len(_sessions.recent(500)),
    }
    if store is None:
        base["hint"] = "观测层被关闭；把 config.yaml 的 observability.enabled 改回 true 即可"
        return base
    base.update(store.stats())
    return base


# ---------------- 指标看板 ----------------

@router.get("/overview")
def overview(hours: float = Query(24, gt=0, le=24 * 90)) -> dict:
    return _obs().overview(hours)


@router.get("/timeseries")
def timeseries(hours: float = Query(24, gt=0, le=24 * 90), buckets: int = Query(24, ge=4, le=96)) -> dict:
    return _obs().timeseries(hours, buckets)


# ---------------- 调用链路 ----------------

@router.get("/traces")
def list_traces(
    kind: str = "",
    status: str = "",
    q: str = "",
    hours: float = Query(0, ge=0, le=24 * 365),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict:
    import time

    since = time.time() - hours * 3600 if hours else None
    return _obs().list_traces(kind=kind, status=status, q=q, since=since, limit=limit, offset=offset)


@router.get("/trace/{trace_id}")
def get_trace(trace_id: str) -> dict:
    data = _obs().get_trace(trace_id)
    if data is None:
        raise HTTPException(404, "链路不存在")
    data["spans"] = [_decode_span(s) for s in data.get("spans") or []]
    data["duration_ms"] = data.get("latency_ms") or 0
    return data


# ---------------- 外部接口调用 ----------------

@router.get("/calls")
def list_calls(
    type: str = "",
    status: str = "",
    q: str = "",
    hours: float = Query(0, ge=0, le=24 * 365),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict:
    import time

    since = time.time() - hours * 3600 if hours else None
    return _obs().list_calls(type=type, status=status, q=q, since=since, limit=limit, offset=offset)


@router.get("/call/{span_id}")
def get_call(span_id: str) -> dict:
    data = _obs().get_call(span_id)
    if data is None:
        raise HTTPException(404, "调用记录不存在")
    return _decode_span(data)


# ---------------- 会话与问答记录 ----------------

@router.get("/sessions")
def list_sessions(limit: int = Query(50, ge=1, le=200), q: str = "") -> dict:
    """会话列表：标题与消息数来自业务库，状态与耗时来自观测库。"""
    items = _sessions.recent(max(limit, 200))
    display = []
    for s in items:
        title = s.get("title") or ""
        if q and q.lower() not in title.lower() and q.lower() not in s["id"].lower():
            continue
        display.append(s)
    display = display[:limit]

    store = get_store()
    rollup: dict[str, dict] = {}
    if store is not None:
        try:
            rollup = store.sessions_rollup()
        except Exception:  # noqa: BLE001  观测不可用时仍返回会话列表
            rollup = {}

    return {
        "items": [{**s, **rollup.get(s["id"], {})} for s in display],
        "total": len(display),
    }


@router.get("/session/{session_id}")
def get_session(session_id: str) -> dict:
    if not _sessions.exists(session_id):
        raise HTTPException(404, "会话不存在")
    messages = _sessions.messages(session_id)
    store = get_store()
    rows = store.traces_for_session(session_id) if store is not None else []
    return {
        "session_id": session_id,
        "messages": messages,
        "traces": rows,
        "stats": {
            "messages": len(messages),
            "traces": len(rows),
            "tokens_in": sum(r.get("tokens_in") or 0 for r in rows),
            "tokens_out": sum(r.get("tokens_out") or 0 for r in rows),
            "latency_ms": sum(r.get("latency_ms") or 0 for r in rows),
        },
    }


# ---------------- 维护 ----------------

@router.post("/prune")
def prune(days: float = Query(30, ge=0), vacuum: bool = False) -> dict:
    """清理过期观测数据。业务会话库不受影响。"""
    return _obs().prune(days=days, vacuum=vacuum)
