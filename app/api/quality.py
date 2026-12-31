"""质量与成本看板：只读观测库，不改观测层。

观测库不可用（未启用 / 文件不存在 / 被锁）时返回 available=false，而不是 500——
看板挂了不能把管理台带崩。

口径三点（与 app/observe/store.py 的 overview 保持一致，但有取舍）：
  - 只读连接一律用 `file:...?mode=ro` URI，绝不打开可写句柄，避免看板把观测库锁住；
  - 统计排除 `running`：未结束的 trace 延迟与 token 都是半成品，计入会把 P95 拉低；
  - 降级率分母用 `usable`：被熔断打断的根 trace 是 `status=error AND gate IS NULL`，
    它没有产生回答，不能算「可回答样本」；这类 trace 单独由 `error_rate` 反映。
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request

from ..auth.deps import auth_store, require_owner, require_permission
from ..auth.store import public_owner_id
from .runtime import ROOT, cfg

router = APIRouter(prefix="/api", tags=["quality"])

_STATUSES = ("passed", "degraded", "give_up", "blocked", "error", "incomplete", "running")


def _obs_conn() -> sqlite3.Connection | None:
    """观测库只读连接；不可用时返回 None，由调用方降级为 available=false。"""
    if not cfg().observability.enabled:
        return None
    path = Path(cfg().observability.db_path)
    if not path.is_absolute():
        path = ROOT / path
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        return None


def _pct(values: list[int], p: float) -> int:
    if not values:
        return 0
    values = sorted(values)
    idx = min(len(values) - 1, max(0, int(round((len(values) - 1) * p))))
    return int(values[idx])


@router.get("/monitor/quality")
def quality(
    hours: float = Query(24, gt=0, le=720),
    _admin: dict = Depends(require_permission("monitor.read")),
) -> dict:
    conn = _obs_conn()
    if conn is None:
        return {"available": False, "window_hours": hours}
    since = time.time() - hours * 3600
    try:
        rows = conn.execute(
            "SELECT status, gate, latency_ms, rounds, attempts, tokens_in, tokens_out"
            " FROM obs_traces WHERE started_at >= ?",
            (since,),
        ).fetchall()
    except sqlite3.Error:
        return {"available": False, "window_hours": hours}
    finally:
        conn.close()

    counts = {s: 0 for s in _STATUSES}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1

    # A cancellation has no delivered answer to evaluate. Recorded token cost is accounted for separately.
    finished = [r for r in rows if r["status"] not in {"running", "cancelled"}]
    usable = [r for r in finished if not (r["status"] == "error" and not r["gate"])]
    base = len(finished) or 1

    gates: dict[str, int] = {}
    for r in finished:
        if r["gate"]:
            gates[r["gate"]] = gates.get(r["gate"], 0) + 1

    latencies = [int(r["latency_ms"] or 0) for r in finished]
    # attempts 从首次交卷开始累计。按请求计数，多次重交也只计一条。
    retries = sum(1 for r in finished if int(r["attempts"] or 0) > 1)

    return {
        "available": True,
        "window_hours": hours,
        "total": len(finished),
        "running": counts.get("running", 0),
        "cancelled": counts.get("cancelled", 0),
        "status": counts,
        "refusal_rate": round(counts.get("give_up", 0) / base, 4),
        "degrade_rate": round(sum(1 for r in usable if r["status"] == "degraded") / (len(usable) or 1), 4),
        "error_rate": round(sum(1 for r in finished if r["status"] == "error") / base, 4),
        "retry_rate": round(retries / base, 4),
        "retry_count": retries,
        "retry_rate_denominator": len(finished),
        "degrade_rate_denominator": len(usable),
        "gate": gates,
        "latency_ms": {"p50": _pct(latencies, 0.5), "p95": _pct(latencies, 0.95)},
        "avg_rounds": round(sum(int(r["rounds"] or 0) for r in finished) / base, 2),
        "tokens": {
            "in": sum(int(r["tokens_in"] or 0) for r in finished),
            "out": sum(int(r["tokens_out"] or 0) for r in finished),
        },
    }


@router.get("/monitor/cost")
def cost(
    hours: float = Query(24, gt=0, le=720),
    _admin: dict = Depends(require_permission("monitor.read")),
) -> dict:
    from ..guard.cost import estimate, priced

    conn = _obs_conn()
    pricing = cfg().pricing
    if conn is None:
        return {"available": False, "window_hours": hours, "priced": priced(pricing), "currency": pricing.currency}
    since = time.time() - hours * 3600
    try:
        rows = conn.execute(
            """SELECT COALESCE(model,'') model, COALESCE(provider,'') provider,
                      SUM(tokens_in) tin, SUM(tokens_out) tout, COUNT(*) n
               FROM obs_traces WHERE started_at >= ?
               GROUP BY model, provider ORDER BY tin DESC""",
            (since,),
        ).fetchall()
    except sqlite3.Error:
        return {"available": False, "window_hours": hours, "priced": priced(pricing), "currency": pricing.currency}
    finally:
        conn.close()

    by_model = [
        {
            "model": r["model"],
            "provider": r["provider"],
            "calls": int(r["n"]),
            "tokens_in": int(r["tin"] or 0),
            "tokens_out": int(r["tout"] or 0),
            "cost": estimate(int(r["tin"] or 0), int(r["tout"] or 0), pricing),
        }
        for r in rows
    ]
    return {
        "available": True,
        "window_hours": hours,
        "priced": priced(pricing),
        "currency": pricing.currency,
        "total": round(sum(m["cost"] for m in by_model), 6),
        "by_model": by_model,
    }


@router.get("/usage")
def usage(request: Request, owner: str = Query("", description="管理员可查指定主体")) -> dict:
    """今日用量：默认本人；管理员不带 owner 时返回全站汇总，带 owner 时查该主体。

    这是唯一一个「非 admin 也能访问、但可能读到他人数据」的端点，
    所以 target 只允许 admin 覆盖：匿名用户即使手工传 owner 也只能看到自己。
    """
    me = require_owner(request)
    user = getattr(request.state, "user", None)
    is_admin = bool(user and user.get("role") == "admin")
    from ..guard.quota import today

    day = today()
    if is_admin and not owner:
        data = auth_store().usage_today_all(day)
    else:
        target = owner if (owner and is_admin) else me
        data = auth_store().usage_on(target, day)
        data.update({"owner_id": public_owner_id(target), "day": day})
    data["currency"] = cfg().pricing.currency
    return data
