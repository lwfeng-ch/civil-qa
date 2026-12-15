"""角色与权限管理接口。

权限点：`admin.roles`（router 级）。

三条不可越过的边界
------------------
1. **内置角色不可改名/删除**（`builtin=1`）：`admin` / `auditor` / `user` 三个名字
   被代码直接引用（`config.auth.register_role` 校验、`require_admin` 的 `role=="admin"`、
   迁移 seed），改名会让「配置说 register_role=user 但库里没有 user」这种启动失败。
2. **仍在被用户占用的角色不可删除**：删掉后那些用户的 `users.role` 指向不存在的角色，
   权限判定返回空集——他们会「能登录但什么都看不见」，比直接报错更难维护。
3. **内置角色的权限点允许改**：这是运维真实需求（例如给 auditor 加 `admin.eval`）。
   代价是它可以被改成空集甚至全量，所以每次授权变更都要写审计 `role.update`。
"""
from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import rbac
from ..auth.deps import auth_store, require_permission

router = APIRouter(
    prefix="/api", tags=["roles"], dependencies=[Depends(require_permission("admin.roles"))]
)

_ROLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


def _audit(request: Request, action: str, target: str, before: Any = "", after: Any = "") -> None:
    user = getattr(request.state, "user", None) or {}
    auth_store().audit(
        action,
        actor=f"u:{user.get('id')}",
        role=user.get("role", "anon"),
        target=target,
        before=before if isinstance(before, str) else json.dumps(before, ensure_ascii=False),
        after=after if isinstance(after, str) else json.dumps(after, ensure_ascii=False),
        ip=request.client.host if request.client else "",
        result="ok",
    )


class RoleCreate(BaseModel):
    name: str
    label: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=200)
    permissions: list[str] = Field(default_factory=list)


class RolePatch(BaseModel):
    label: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=200)
    permissions: list[str] | None = None


def _check_permissions(perms: list[str]) -> list[str]:
    """校验权限点合法并去重排序。`*` 只在代码内置角色里出现，不接受 API 传入。"""
    bad = [p for p in perms if p not in rbac.ALL_PERMISSIONS]
    if bad:
        raise HTTPException(
            400, f"未知权限点：{', '.join(sorted(set(bad))[:5])}",
            headers={"X-Error-Code": "permission.unknown"},
        )
    return sorted(set(perms))


@router.get("/roles")
def list_roles() -> dict:
    return {"items": auth_store().list_roles()}


@router.post("/roles", status_code=201)
def create_role(body: RoleCreate, request: Request) -> dict:
    if not _ROLE_NAME_RE.match(body.name):
        raise HTTPException(
            400, "角色名需小写字母开头，2–32 位，仅允许小写字母、数字与下划线",
            headers={"X-Error-Code": "role.name.invalid"},
        )
    store = auth_store()
    if store.role_exists(body.name):
        raise HTTPException(409, "角色已存在", headers={"X-Error-Code": "role.exists"})
    perms = _check_permissions(body.permissions)
    store.create_role(body.name, body.label, body.description, perms)
    _audit(
        request, "role.create", body.name,
        after={"label": body.label, "permissions": perms},
    )
    return {"role": store.get_role(body.name)}


@router.patch("/roles/{name}")
def patch_role(name: str, body: RolePatch, request: Request) -> dict:
    store = auth_store()
    row = store.get_role(name)
    if row is None:
        raise HTTPException(404, "角色不存在")
    if body.permissions is not None and name == rbac.SUPERUSER_ROLE:
        # 超级角色的权限是**读取侧不变量**（恒等于目录全量）。接受这次写入然后忽略，
        # 会让管理员以为改了但不生效；明确 409 才是诚实的。
        raise HTTPException(
            409, "系统管理员的权限恒为全部权限点，不可编辑",
            headers={"X-Error-Code": "role.superuser.readonly"},
        )
    perms = _check_permissions(body.permissions) if body.permissions is not None else None
    store.update_role(name, label=body.label, description=body.description, permissions=perms)
    after: dict = {}
    if body.label is not None:
        after["label"] = body.label
    if body.description is not None:
        after["description"] = body.description
    if perms is not None:
        after["permissions"] = perms
    _audit(
        request, "role.update", name,
        before={"label": row["label"], "permissions": row["permissions"]}, after=after,
    )
    return {"role": store.get_role(name)}


@router.delete("/roles/{name}")
def delete_role(name: str, request: Request) -> dict:
    store = auth_store()
    row = store.get_role(name)
    if row is None:
        raise HTTPException(404, "角色不存在")
    if row.get("builtin"):
        raise HTTPException(
            409, "内置角色不可删除", headers={"X-Error-Code": "role.builtin"}
        )
    used = store.user_count_for_role(name)
    if used:
        raise HTTPException(
            409, f"仍有 {used} 个用户使用该角色，请先调整这些用户的角色",
            headers={"X-Error-Code": "role.in_use"},
        )
    store.delete_role(name)
    _audit(request, "role.delete", name, before={"label": row["label"]})
    return {"ok": True, "name": name}


@router.get("/permissions")
def list_permissions() -> dict:
    items = auth_store().list_permissions()
    # 分组顺序按代码目录排（运维认知顺序），而不是按名字的字典序。
    order = {p[2]: i for i, p in enumerate(rbac.PERMISSION_CATALOG)}
    groups = sorted({i["group_name"] for i in items}, key=lambda g: order.get(g, 999))
    return {"items": items, "groups": groups, "total": len(items)}
