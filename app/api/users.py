"""用户管理接口（基础数据管理）。

权限点：`admin.users`（router 级）。
设计取舍
--------
1. **不提供物理删除**。`DELETE /users/{id}` 一律不实现：审计日志按 `actor` 记录
   的是 `u:<id>`，删掉用户后历史记录就指向一个不存在的对象，"谁在何时做了什么"
   将无法回溯。下线一律用 `disabled=1`（既有 `set_disabled` 已能让会话立即失效）。
2. **拒绝自锁**：把最后一个启用中的管理员降级/禁用会让系统再也进不了控制台，
   而修复手段只有直接改 SQLite。两处硬拦：最后一个 admin、以及管理员改自己。
3. 所有变更写审计，`before`/`after` 里**永不出现任何密码相关值**。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..auth.deps import (
    auth_store,
    require_permission,
    validate_password,
    validate_username,
)
from .runtime import cfg as _cfg

router = APIRouter(
    prefix="/api", tags=["users"], dependencies=[Depends(require_permission("admin.users"))]
)


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _actor(request: Request) -> tuple[str, str]:
    user = getattr(request.state, "user", None) or {}
    return f"u:{user.get('id')}", user.get("role", "anon")


def _audit(request: Request, action: str, target: str, before: Any = "", after: Any = "") -> None:
    actor, role = _actor(request)
    auth_store().audit(
        action,
        actor=actor,
        role=role,
        target=target,
        before=before if isinstance(before, str) else json.dumps(before, ensure_ascii=False, default=str),
        after=after if isinstance(after, str) else json.dumps(after, ensure_ascii=False, default=str),
        ip=_ip(request),
        result="ok",
    )


class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "user"
    display_name: str = Field(default="", max_length=40)


class UserPatch(BaseModel):
    role: str | None = None
    disabled: bool | None = None
    display_name: str | None = Field(default=None, max_length=40)


class PasswordReset(BaseModel):
    password: str


@router.get("/users")
def list_users(
    q: str = "",
    role: str = "",
    disabled: str = Query("", description="true / false / 空"),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> dict:
    flag: bool | None = None
    if disabled.strip().lower() in {"true", "1", "yes"}:
        flag = True
    elif disabled.strip().lower() in {"false", "0", "no"}:
        flag = False
    items, total = auth_store().list_users(q=q, role=role, disabled=flag, page=page, size=size)
    return {"items": items, "total": total, "page": page, "size": size}


@router.post("/users", status_code=201)
def create_user(body: UserCreate, request: Request) -> dict:
    err = validate_username(body.username)
    if err:
        raise HTTPException(400, err, headers={"X-Error-Code": "auth.username.invalid"})
    err = validate_password(body.password, _cfg().auth.password_min_len)
    if err:
        raise HTTPException(400, err, headers={"X-Error-Code": "auth.password.weak"})
    store = auth_store()
    if not store.role_exists(body.role):
        raise HTTPException(400, "角色不存在", headers={"X-Error-Code": "role.unknown"})
    if store.get_by_username(body.username) is not None:
        raise HTTPException(409, "用户名已存在", headers={"X-Error-Code": "auth.username.taken"})
    uid = store.create_user(
        body.username, body.password, role=body.role, display_name=body.display_name
    )
    _audit(
        request,
        "user.create",
        body.username,
        after={"id": uid, "role": body.role, "display_name": body.display_name},
    )
    return {"user": _public_user(uid)}


@router.patch("/users/{uid}")
def patch_user(uid: int, body: UserPatch, request: Request) -> dict:
    store = auth_store()
    row = store.get_user(uid)
    if row is None:
        raise HTTPException(404, "用户不存在")
    me = getattr(request.state, "user", None) or {}
    before = {
        "role": row.get("role"),
        "disabled": bool(row.get("disabled")),
        "display_name": row.get("display_name") or "",
    }
    fields: dict[str, Any] = {}
    if body.display_name is not None:
        fields["display_name"] = body.display_name
    if body.role is not None and body.role != row.get("role"):
        if not store.role_exists(body.role):
            raise HTTPException(400, "角色不存在", headers={"X-Error-Code": "role.unknown"})
        # 自锁防线一：不允许把自己降级。管理员误操作自己是最常见的一类锁定。
        if me.get("id") == uid and row.get("role") == "admin" and body.role != "admin":
            raise HTTPException(
                409, "不能修改自己的管理员角色", headers={"X-Error-Code": "user.self_demote"}
            )
        # 自锁防线二：不允许留下 0 个启用中的管理员。
        if row.get("role") == "admin" and body.role != "admin":
            if store.count_active_admins() <= 1:
                raise HTTPException(
                    409, "系统至少需要一个启用中的管理员", headers={"X-Error-Code": "user.last_admin"}
                )
        fields["role"] = body.role
    if body.disabled is not None and bool(body.disabled) != bool(row.get("disabled")):
        if me.get("id") == uid and body.disabled:
            raise HTTPException(
                409, "不能禁用自己的账号", headers={"X-Error-Code": "user.self_disable"}
            )
        if body.disabled and row.get("role") == "admin" and store.count_active_admins() <= 1:
            raise HTTPException(
                409, "系统至少需要一个启用中的管理员", headers={"X-Error-Code": "user.last_admin"}
            )
        fields["disabled"] = 1 if body.disabled else 0
    if not fields:
        return {"user": _public_user(uid), "changed": False}
    store.update_user(uid, **fields)
    after = {
        "role": fields.get("role", before["role"]),
        "disabled": bool(fields.get("disabled", 1 if before["disabled"] else 0)),
        "display_name": fields.get("display_name", before["display_name"]),
    }
    _audit(request, "user.update", str(uid), before=before, after=after)
    return {"user": _public_user(uid), "changed": True}


@router.post("/users/{uid}/password")
def reset_password(uid: int, body: PasswordReset, request: Request) -> dict:
    store = auth_store()
    row = store.get_user(uid)
    if row is None:
        raise HTTPException(404, "用户不存在")
    err = validate_password(body.password, _cfg().auth.password_min_len)
    if err:
        raise HTTPException(400, err, headers={"X-Error-Code": "auth.password.weak"})
    store.set_password(uid, body.password)
    revoked = store.revoke_all_sessions(uid)
    # 审计只记「设了一次密码」与撤销条数，绝不记密码本身
    _audit(
        request, "user.password.reset", str(uid), after={"password_set": True, "revoked": revoked}
    )
    return {"ok": True, "revoked_sessions": revoked}


def _public_user(uid: int) -> dict:
    row = auth_store().get_user(uid)
    if row is None:
        raise HTTPException(404, "用户不存在")
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "display_name": row.get("display_name") or "",
        "role": row["role"],
        "disabled": bool(row["disabled"]),
        "created_at": row.get("created_at"),
        "last_login_at": row.get("last_login_at"),
        "updated_at": row.get("updated_at"),
    }
