"""身份端点：注册、登录、登出、当前用户、改密、会话管理。

本模块是身份系统的唯一入口。所有对 token 原文的接触都在这里（Cookie 读写），
其余模块只从 `request.state` 取已校验的身份——工具/路由内部不信任任何外部传入的身份参数。
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..auth.deps import (
    ADMIN_COOKIE,
    OWNER_COOKIE,
    admin_cookie_kwargs,
    auth_store,
    login_failed,
    login_guard,
    login_succeeded,
    me_payload,
    new_owner_id,
    owner_cookie_kwargs,
    validate_password,
    validate_username,
)
from ..auth.rbac import REGISTERABLE_ROLES
from .runtime import cfg as _cfg
from .runtime import store as _chat_store

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginReq(BaseModel):
    username: str
    password: str


class RegisterReq(BaseModel):
    username: str
    password: str
    display_name: str = Field(default="", max_length=40)


class PasswordChangeReq(BaseModel):
    old_password: str
    new_password: str


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _audit(request: Request, action: str, *, actor: str, role: str, target: str = "",
           after: str = "", result: str = "ok") -> None:
    auth_store().audit(
        action, actor=actor, role=role, target=target, after=after,
        ip=_ip(request), result=result,
    )


def _issue_session(
    request: Request, user: dict, migrated: int = 0, status_code: int = 200
) -> JSONResponse:
    """登录成功后统一签发：TTL、并发上限、审计、Cookie、响应体。

    注册与登录共用这一段。分开写两次必然漂移（一处改了 TTL/并发上限，另一处忘了）。

    `status_code` 必须显式传给 JSONResponse：路由装饰器上的 `status_code=201`
    会被**返回的 Response 对象**覆盖（FastAPI 只在返回 dict 时才套用装饰器状态码）。
    实测注册返回 200 而不是 201，正是这个原因——契约要求 201。
    """
    cfg = _cfg()
    ttl = int(cfg.auth.session_ttl_s)
    token, expires = auth_store().create_session(
        user["id"],
        ttl_s=ttl,
        ip=_ip(request),
        user_agent=request.headers.get("user-agent", ""),
        max_sessions=int(cfg.auth.max_sessions_per_user),
    )
    authed = {"id": user["id"], "username": user["username"], "role": user["role"]}
    resp = JSONResponse(
        {
            "user": me_payload(authed),
            "expires_at": expires,
            "migrated_sessions": migrated,
        },
        status_code=status_code,
    )
    resp.set_cookie(ADMIN_COOKIE, token, **admin_cookie_kwargs(ttl))
    resp.set_cookie(OWNER_COOKIE, new_owner_id(), **owner_cookie_kwargs())
    return resp


def _migrate_anon(request: Request, user_id: int) -> int:
    """把当前浏览器的匿名会话迁到该用户名下；来源只允许中间件写入的 a_ 值。"""
    anon = getattr(request.state, "anon_owner", "")
    if not anon.startswith("a_"):
        return 0
    return _chat_store().migrate_owner(anon, f"u:{user_id}")


@router.post("/register", status_code=201)
def register(req: RegisterReq, request: Request):
    cfg = _cfg()
    if not cfg.auth.allow_register:
        # 开关关掉时不消耗限流桶：这是配置决定的拒绝，不是攻击信号。
        raise HTTPException(
            403, "本站未开放自助注册", headers={"X-Error-Code": "auth.register.disabled"}
        )
    ip = _ip(request)
    login_guard(ip)

    err = validate_username(req.username)
    if err:
        raise HTTPException(400, err, headers={"X-Error-Code": "auth.username.invalid"})
    err = validate_password(req.password, cfg.auth.password_min_len)
    if err:
        raise HTTPException(400, err, headers={"X-Error-Code": "auth.password.weak"})

    role = cfg.auth.register_role
    # 配置在启动期已校验过 register_role ∈ REGISTERABLE_ROLES，这里再兜一次：
    # 运行期有人热改 cfg 时不能因此发出一个管理员账号。
    if role not in REGISTERABLE_ROLES:
        role = "user"

    store = auth_store()
    if store.get_by_username(req.username) is not None:
        login_failed(ip)
        _audit(
            request, "auth.register.fail", actor="anon", role="anon",
            target=req.username, after="用户名已存在", result="denied",
        )
        raise HTTPException(
            409, "用户名已存在", headers={"X-Error-Code": "auth.username.taken"}
        )

    uid = store.create_user(req.username, req.password, role=role,
                            display_name=req.display_name or req.username)
    login_succeeded(ip)
    _audit(
        request, "auth.register", actor=f"u:{uid}", role=role,
        target=req.username, after=f"role={role}",
    )
    migrated = _migrate_anon(request, uid)
    return _issue_session(
        request, {"id": uid, "username": req.username, "role": role}, migrated, status_code=201
    )


@router.post("/login")
def login(req: LoginReq, request: Request):
    ip = _ip(request)
    login_guard(ip)
    user = auth_store().verify_login(req.username, req.password)
    if not user:
        login_failed(ip)
        _audit(
            request, "auth.login.fail", actor="anon", role="anon",
            target=req.username, result="denied",
        )
        raise HTTPException(401, "用户名或密码错误")

    login_succeeded(ip)
    _audit(request, "auth.login.success", actor=f"u:{user['id']}", role=user["role"])
    migrated = _migrate_anon(request, user["id"])
    return _issue_session(request, user, migrated)


@router.post("/logout")
def logout(request: Request):
    token = request.cookies.get(ADMIN_COOKIE, "")
    if token:
        auth_store().revoke_session(token)
    user = getattr(request.state, "user", None)
    _audit(
        request, "auth.logout",
        actor=f"u:{user['id']}" if user else "anon",
        role=user.get("role", "anon") if user else "anon",
    )
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(ADMIN_COOKIE, path="/")
    return resp


@router.get("/me")
def me(request: Request):
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "未登录", headers={"X-Error-Code": "auth.required"})
    return {"user": me_payload(user)}


@router.post("/password")
def change_password(body: PasswordChangeReq, request: Request) -> dict:
    """改自己的密码。成功后**撤销除当前会话外的全部会话**。

    为什么必须撤销其他会话：密码泄漏的处置动作就是「改密」，如果旧会话仍然有效，
    改密对已经拿到 Cookie 的攻击者毫无作用——这正是改密功能的全部意义。
    """
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "未登录", headers={"X-Error-Code": "auth.required"})
    store = auth_store()
    row = store.get_user(int(user["id"]))
    if row is None:
        raise HTTPException(404, "用户不存在")
    from ..auth.store import verify_password

    if not verify_password(body.old_password, row["password_hash"]):
        _audit(
            request, "auth.password.change", actor=f"u:{user['id']}", role=user.get("role", "anon"),
            after="原密码错误", result="denied",
        )
        raise HTTPException(
            400, "原密码错误", headers={"X-Error-Code": "auth.password.mismatch"}
        )
    err = validate_password(body.new_password, _cfg().auth.password_min_len)
    if err:
        raise HTTPException(400, err, headers={"X-Error-Code": "auth.password.weak"})
    if body.old_password == body.new_password:
        raise HTTPException(
            400, "新密码不能与原密码相同", headers={"X-Error-Code": "auth.password.same"}
        )
    store.set_password(int(user["id"]), body.new_password)
    keep = request.cookies.get(ADMIN_COOKIE, "")
    revoked = store.revoke_all_sessions(int(user["id"]), keep_token=keep)
    _audit(
        request, "auth.password.change", actor=f"u:{user['id']}", role=user.get("role", "anon"),
        after=json.dumps({"password_set": True, "revoked": revoked}, ensure_ascii=False),
    )
    return {"ok": True, "revoked_sessions": revoked}


@router.get("/sessions")
def my_sessions(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "未登录", headers={"X-Error-Code": "auth.required"})
    token = request.cookies.get(ADMIN_COOKIE, "")
    return {
        "items": auth_store().list_sessions(int(user["id"]), current_token=token),
    }


@router.delete("/sessions/{key}")
def revoke_my_session(key: str, request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "未登录", headers={"X-Error-Code": "auth.required"})
    ok = auth_store().revoke_session_by_key(int(user["id"]), key)
    if not ok:
        # 不存在与不属于本人统一 404：不泄露会话是否存在（与既有会话接口同口径）
        raise HTTPException(404, "会话不存在")
    _audit(
        request, "auth.session.revoke", actor=f"u:{user['id']}", role=user.get("role", "anon"),
        target=key,
    )
    return {"ok": True, "session_key": key}
