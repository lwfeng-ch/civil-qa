"""审计日志查询接口。

权限点：`admin.audit`。

为什么审计查询本身也要审计
--------------------------
"谁看了审计"是审计系统自身必须回答的问题——否则一个有 `admin.audit` 权限的人可以
随意翻查别人的登录 IP 与越权记录而不留痕。但这会产生一个自反馈循环：
每次查询都写一行 `audit.query`，而这些行本身又会被下一次查询列出。
处理方式与既有 `access.denied` 的 401 去重一致：**同 IP + 同查询形状 60 秒内只记一次**
（复用 `runtime.note_denied`），并且只在确实返回了数据时才记。
这样既有留痕，又不会把审计表灌满自引用噪音。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from ..auth.deps import auth_store, require_permission

router = APIRouter(
    prefix="/api", tags=["audit"], dependencies=[Depends(require_permission("admin.audit"))]
)


@router.get("/audit")
def query_audit(
    request: Request,
    action: str = "",
    actor: str = "",
    result: str = "",
    q: str = "",
    hours: float = Query(0, ge=0, le=24 * 365),
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
) -> dict:
    items, total = auth_store().query_audit(
        action=action, actor=actor, result=result, q=q, hours=hours, page=page, size=size
    )
    if items:
        _audit_query(request, action, actor, result, q, hours)
    return {"items": items, "total": total, "page": page, "size": size}


@router.get("/audit/actions")
def audit_actions() -> dict:
    return {"items": auth_store().audit_actions()}


def _audit_query(
    request: Request, action: str, actor: str, result: str, q: str, hours: float
) -> None:
    from .runtime import note_denied

    ip = request.client.host if request.client else "unknown"
    shape = f"{action}|{actor}|{result}|{q}|{hours}"
    if not note_denied(f"audit:{ip}:{shape}", ttl=60.0):
        return
    user = getattr(request.state, "user", None) or {}
    auth_store().audit(
        "audit.query",
        actor=f"u:{user.get('id')}",
        role=user.get("role", "anon"),
        target="audit_log",
        after=f"action={action or '*'} actor={actor or '*'} result={result or '*'} "
        f"q={q or '*'} hours={hours or 0}",
        ip=ip,
        result="ok",
    )
