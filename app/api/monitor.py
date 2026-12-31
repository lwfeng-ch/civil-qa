"""监控平台接口：链路、外部调用、会话、指标。

与 QA 接口共用同一个 FastAPI 进程（同端口启动），因此不存在跨服务鉴权与时钟偏差问题；
数据源只有两个：观测库 data/observability.db（运行事实）与 data/sessions.db（会话事实）。

权限：只读端点要求 `monitor.read`（auditor 也有），`POST /prune` 要求 `monitor.admin`
（不可逆操作，只给管理员）。router 级不再挂粗粒度 `require_admin`——那会让 auditor
这个「只读追溯」角色无法使用监控平台，而它正是该角色的主要用途。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth.deps import permissions_of, require_permission
from ..chat.store import ChatStore
from ..observe import get_store
from ..observe.store import ObsStore

ROOT = Path(__file__).resolve().parent.parent.parent
router = APIRouter(prefix="/api/monitor", tags=["monitor"])

_read = Depends(require_permission("monitor.read"))
_admin = Depends(require_permission("monitor.admin"))

_sessions: ChatStore | None = None


def _session_store() -> ChatStore:
    """会话库**惰性**打开。

    模块导入期就 `ChatStore(ROOT/"data"/"sessions.db")` 会在 `CIVIL_QA_SESSIONS_DB`
    已设置（测试隔离）时仍然去建真实库，正是 2026-12-13 那次「测试污染生产库」的
    同型缺陷。改为首次调用时走 `app.api.runtime.store()`，与问答链路用同一个实例与
    同一个路径来源，两条链路的口径不会再分叉。
    """
    global _sessions
    if _sessions is None:
        from .runtime import store as _runtime_store

        _sessions = _runtime_store()
    return _sessions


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
def obs_status(_: dict = _read) -> dict:
    store = get_store()
    base: dict[str, object] = {
        "enabled": store is not None,
        "sessions": len(_session_store().recent(500)),
    }
    if store is None:
        base["hint"] = "观测层被关闭；把 config.yaml 的 observability.enabled 改回 true 即可"
        return base
    base.update(store.stats())
    return base


# ---------------- 指标看板 ----------------

@router.get("/overview")
def overview(hours: float = Query(24, gt=0, le=24 * 90), _: dict = _read) -> dict:
    data = _obs().overview(hours)
    traces = data["traces"]
    cancelled = traces["by_status"].get("cancelled", 0)
    if cancelled:
        denominator = traces["total"] - traces["running"] - cancelled
        quality = data["quality"]
        quality["pass_rate"] = round(traces["passed"] / denominator, 4) if denominator else 0.0
        quality["fail_rate"] = round(traces["failed"] / denominator, 4) if denominator else 0.0
        for gate in ("cancelled", "user_cancelled"):
            quality["gates"].pop(gate, None)
    return data


@router.get("/timeseries")
def timeseries(
    hours: float = Query(24, gt=0, le=24 * 90),
    buckets: int = Query(24, ge=4, le=96),
    _: dict = _read,
) -> dict:
    # Keep the original observation-store contract for historical replay. Its
    # failed bucket includes every finished non-pass, including user cancellation.
    # Both reads share one SQLite snapshot, so a late cancellation cannot move buckets.
    st = _obs()
    connection = st._conn()
    with connection:
        connection.execute("BEGIN")
        series = st.timeseries(hours, buckets)
        slots = series["buckets"]
        start = slots[0]["t"]
        step = hours * 3600 / len(slots)
        for row in connection.execute(
            "SELECT started_at FROM obs_traces WHERE status='cancelled' AND started_at>=?", (start,)
        ):
            index = min(len(slots) - 1, int((row["started_at"] - start) / step))
            slot = slots[index]
            slot["failed"] -= 1
            slot["cancelled"] = slot.get("cancelled", 0) + 1
    return series


# ---------------- 调用链路 ----------------

@router.get("/traces")
def list_traces(
    kind: str = "",
    status: str = "",
    q: str = "",
    hours: float = Query(0, ge=0, le=24 * 365),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: dict = _read,
) -> dict:
    import time

    since = time.time() - hours * 3600 if hours else None
    return _obs().list_traces(kind=kind, status=status, q=q, since=since, limit=limit, offset=offset)


@router.get("/trace/{trace_id}")
def get_trace(trace_id: str, _: dict = _read) -> dict:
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
    _: dict = _read,
) -> dict:
    import time

    since = time.time() - hours * 3600 if hours else None
    return _obs().list_calls(type=type, status=status, q=q, since=since, limit=limit, offset=offset)


@router.get("/call/{span_id}")
def get_call(span_id: str, _: dict = _read) -> dict:
    data = _obs().get_call(span_id)
    if data is None:
        raise HTTPException(404, "调用记录不存在")
    return _decode_span(data)


# ---------------- 会话与问答记录 ----------------

@router.get("/sessions")
def list_sessions(
    limit: int = Query(50, ge=1, le=200), q: str = "", _: dict = _read
) -> dict:
    """会话列表：标题与消息数来自业务库，状态与耗时来自观测库。"""
    items = _session_store().recent(max(limit, 200))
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

    # 匿名 owner_id 同时用作身份 Cookie，合并观测字段后再剔除。
    rows = [{**s, **rollup.get(s["id"], {})} for s in display]
    for row in rows:
        row.pop("owner_id", None)
    return {"items": rows, "total": len(rows)}


@router.get("/session/{session_id}")
def get_session(session_id: str, user: dict = _read) -> dict:
    st = _session_store()
    if not st.exists(session_id):
        raise HTTPException(404, "会话不存在")
    messages = st.messages(session_id)
    if "admin.feedback" not in permissions_of(user):
        messages = [{key: value for key, value in msg.items() if key != "feedback"} for msg in messages]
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
def prune(
    days: float = Query(30, ge=0), vacuum: bool = False, _: dict = _admin
) -> dict:
    """清理过期观测数据。业务会话库不受影响。"""
    return _obs().prune(days=days, vacuum=vacuum)
