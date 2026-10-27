"""身份端点：登录、登出、当前用户。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..auth.deps import (
    ADMIN_COOKIE,
    OWNER_COOKIE,
    admin_cookie_kwargs,
    auth_store,
    login_failed,
    login_guard,
    login_succeeded,
    new_owner_id,
    owner_cookie_kwargs,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginReq(BaseModel):
    username: str
    password: str


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/login")
def login(req: LoginReq, request: Request):
    ip = _ip(request)
    login_guard(ip)
    user = auth_store().verify_login(req.username, req.password)
    if not user:
        login_failed(ip)
        auth_store().audit(
            "auth.login.fail", actor="anon", role="anon", target=req.username, ip=ip, result="denied"
        )
        raise HTTPException(401, "用户名或密码错误")

    login_succeeded(ip)
    ttl = 28800
    from ..api.runtime import cfg as _cfg

    ttl = int(_cfg().auth.session_ttl_s)
    token, expires = auth_store().create_session(
        user["id"], ttl_s=ttl, ip=ip, user_agent=request.headers.get("user-agent", "")
    )

    # 把当前浏览器的匿名会话迁到该用户；来源只允许中间件写入的 a_ 值
    anon = getattr(request.state, "anon_owner", "")
    migrated = 0
    if anon.startswith("a_"):
        from ..api.runtime import store as _store

        migrated = _store().migrate_owner(anon, f"u:{user['id']}")

    auth_store().audit(
        "auth.login.success", actor=f"u:{user['id']}", role=user["role"], ip=ip, result="ok"
    )

    resp = JSONResponse(
        {
            "user": {"id": user["id"], "username": user["username"], "role": user["role"]},
            "expires_at": expires,
            "migrated_sessions": migrated,
        }
    )
    resp.set_cookie(ADMIN_COOKIE, token, **admin_cookie_kwargs(ttl))
    resp.set_cookie(OWNER_COOKIE, new_owner_id(), **owner_cookie_kwargs())
    return resp


@router.post("/logout")
def logout(request: Request):
    token = request.cookies.get(ADMIN_COOKIE, "")
    if token:
        auth_store().revoke_session(token)
    user = getattr(request.state, "user", None)
    auth_store().audit(
        "auth.logout",
        actor=f"u:{user['id']}" if user else "anon",
        role=user.get("role", "anon") if user else "anon",
        ip=_ip(request),
        result="ok",
    )
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(ADMIN_COOKIE, path="/")
    return resp


@router.get("/me")
def me(request: Request):
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "未登录")
    return {"user": user}
