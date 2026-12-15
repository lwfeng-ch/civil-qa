"""RBAC 契约：权限点目录、内置角色、菜单投影、与路由的机械一致性。

为什么需要「目录 ↔ 端点」双向守卫
-------------------------------
权限点的事实源是代码（`app/auth/rbac.py::PERMISSION_CATALOG`）。如果某处
`require_permission("x")` 写了一个目录里没有的点，判定将恒为假——那条路由
**任何人都进不去**，而且不会报错、不会崩，只是永远 403。这类「静默永久拒绝」
是本轮最需要自动化守住的一类缺陷。

反向（目录里有、代码里没人用）同样要守：多出来的权限点会出现在授权矩阵里，
管理员勾了它却没有任何效果，那是在骗运维。
"""
from __future__ import annotations

import pathlib
import re

import pytest

from app.auth import rbac

APIDIR = pathlib.Path(__file__).resolve().parent.parent / "app" / "api"

#: 这些权限点由「路由装饰器之外」的代码判定，或用于前端菜单投影，
#: 因此不属于「必须能在 app/api/*.py 里 grep 到 require_permission 调用」的集合。
#: 逐条写清理由，而不是用一个宽松的正则把它们一起放过。
_NOT_WIRED_IN_API = {
    # qa.use / qa.history 由 require_owner 兜住：问答链路对所有合法身份开放
    # （含匿名 a_ owner），而 RBAC 只约束登录用户的角色。把它们写进 require_owner
    # 会让匿名问答整体 401，那会推翻「问答页无需登录」这条既有产品约定。
    "qa.use": "问答链路由 require_owner 兜住（匿名可用，不进入 RBAC）",
    "qa.history": "同上：本人会话的隔离由 ChatStore.owns 保证",
    # admin.dashboard / admin.bench / admin.retrieval / admin.corpus / admin.eval /
    # admin.traces 是**纯前端页面权限**：这些页面的数据来自同一批只有管理员能调的
    # 后端端点（/api/stats、/api/retrieval、/api/articles、/api/eval/*、/api/traces），
    # 那些端点由 router 级 `require_admin`（admin.py）兜住，因此页面上再挂一层
    # require_permission 不会增加任何安全边界，只会让 auditor 连只读页面也打不开。
    # 它们的真实作用是**菜单投影 + 前端路由守卫**：决定「侧栏里有没有这一项、
    # 手输 URL 时弹不弹 403」。所以它们不是「授权矩阵骗人」，而是「页面级权限点」。
    "admin.dashboard": "纯前端页面权限（数据端点由 admin.py 的 require_admin 兜住）",
    "admin.bench": "同上",
    "admin.retrieval": "同上",
    "admin.corpus": "同上",
    "admin.eval": "同上",
    "admin.traces": "同上",
}


def test_permission_catalog_unique_and_wellformed():
    names = [p[0] for p in rbac.PERMISSION_CATALOG]
    assert len(names) == len(set(names)), "权限点不得重复"
    for name, label, group, desc in rbac.PERMISSION_CATALOG:
        assert re.match(r"^[a-z][a-z0-9]*(\.[a-z][a-z0-9_]*)+$", name), f"权限点命名不合规：{name}"
        assert label and group and desc, f"{name} 的展示字段不得为空"
        assert desc != label, f"{name} 的说明不得只是复述显示名"


def test_all_permissions_matches_catalog():
    assert rbac.ALL_PERMISSIONS == frozenset(p[0] for p in rbac.PERMISSION_CATALOG)


def test_builtin_roles_reference_known_permissions():
    for role, spec in rbac.BUILTIN_ROLES.items():
        assert re.match(r"^[a-z][a-z0-9_]*$", role), f"角色名不合规：{role}"
        perms = spec["permissions"]
        if perms == ("*",):
            assert rbac.expand(perms) == rbac.ALL_PERMISSIONS
            continue
        unknown = set(perms) - rbac.ALL_PERMISSIONS
        assert not unknown, f"角色 {role} 引用了未知权限点：{sorted(unknown)}"


def test_admin_role_has_every_permission():
    assert rbac.expand(rbac.BUILTIN_ROLES["admin"]["permissions"]) == rbac.ALL_PERMISSIONS


def test_registerable_roles_are_non_admin():
    """注册默认角色不能是 admin / 任何拥有 admin 权限的角色。

    开放注册的实例只要有人把 `auth.register_role` 写成 admin，等于把管理台交出去。
    `validate_config` 会拦，但那是运行期；这里守住「白名单本身」不含管理角色。
    """
    assert "admin" not in rbac.REGISTERABLE_ROLES
    for role in rbac.REGISTERABLE_ROLES:
        assert role in rbac.BUILTIN_ROLES, f"可注册角色 {role} 必须是内置角色"
        perms = rbac.expand(rbac.BUILTIN_ROLES[role]["permissions"])
        admin_only = perms & {"admin.users", "admin.roles", "admin.config.write", "admin.audit"}
        assert not admin_only, f"可注册角色 {role} 不得含管理权限点：{sorted(admin_only)}"


def test_every_catalog_permission_is_wired_or_documented():
    """每个权限点要么在 app/api/*.py 里被 require_permission 使用，要么在豁免表里。

    守卫方向：目录 → 代码。防止「授权矩阵里有一项，勾了没用」。
    """
    used: set[str] = set()
    for p in APIDIR.glob("*.py"):
        used |= set(re.findall(r'require_permission\(\s*["\']([^"\']+)["\']\s*\)', p.read_text(encoding="utf-8")))
    unwired = rbac.ALL_PERMISSIONS - used - set(_NOT_WIRED_IN_API)
    assert not unwired, (
        f"以下权限点在目录里但没有任何端点使用，授权矩阵会骗人：{sorted(unwired)}"
    )


def test_no_unknown_permission_in_api():
    """守卫方向：代码 → 目录。防止拼错的权限点导致某路由永久 403。"""
    used: set[str] = set()
    for p in APIDIR.glob("*.py"):
        used |= set(re.findall(r'require_permission\(\s*["\']([^"\']+)["\']\s*\)', p.read_text(encoding="utf-8")))
    unknown = used - rbac.ALL_PERMISSIONS
    assert not unknown, f"代码里引用了目录外的权限点（该路由会永久 403）：{sorted(unknown)}"


def test_menu_spec_paths_are_unique_and_perm_known():
    paths = [m[1] for m in rbac.MENU_SPEC]
    assert len(paths) == len(set(paths)), "菜单路径不得重复"
    for _group, path, label, perm, _flag in rbac.MENU_SPEC:
        assert path.startswith("/"), f"菜单路径必须是绝对路径：{path}"
        assert label, f"{path} 缺少显示名"
        assert perm in rbac.ALL_PERMISSIONS, f"{path} 引用了未知权限点 {perm}"


def test_menu_matches_frontend_router_meta():
    """后端 MENU_SPEC 与前端 main.js 的 `meta.perm` 必须逐项一致。

    两者不同源时的两个失效形态：
      - 菜单有、路由说没权限 → 点了就 403；
      - 路由有、菜单没有 → 幽灵页面（只能靠手输 URL 进入，权限校验却生效）。
    这条守卫用正则读前端源码，不引入 JS 测试工具链（本仓库没有前端单测设施）。
    """
    main_js = pathlib.Path(__file__).resolve().parent.parent / "web" / "src" / "main.js"
    src = main_js.read_text(encoding="utf-8")
    # 形如：path: '/admin/users', ... perm: 'admin.users'
    pairs = dict(re.findall(r"path:\s*'([^']+)'[^}]*?perm:\s*'([^']+)'", src))
    for _group, path, _label, perm, _flag in rbac.MENU_SPEC:
        assert path in pairs, f"前端路由缺少 {path}（或有 perm 的路径写错）"
        assert pairs[path] == perm, f"{path} 的前端 perm={pairs[path]} 与后端 {perm} 不一致"
    # 反向：前端声明了 perm 但后端菜单没有 → 幽灵入口。
    # 详情页（含 `:` 参数的）是菜单项的**下钻**，它继承父级权限点、不出现在菜单里，
    # 属于合法形态，按父子一致性单独校验而不是当作幽灵入口。
    backend_paths = {m[1] for m in rbac.MENU_SPEC}
    extra = {
        p for p, _perm in pairs.items()
        if p not in backend_paths and p.startswith(("/admin/", "/obs/")) and ":" not in p
    }
    assert not extra, f"前端有 perm 守卫但后端菜单未登记（幽灵入口）：{sorted(extra)}"

    # 详情页继承父级：/obs/traces/:id 的 perm 必须与 /obs/traces 相同
    for p, perm in pairs.items():
        if ":" not in p:
            continue
        parent = p.rsplit("/", 1)[0]
        assert parent in pairs, f"详情页 {p} 的父路由 {parent} 未声明 perm"
        assert pairs[parent] == perm, f"详情页 {p} 的 perm={perm} 与父级 {pairs[parent]} 不一致"


def test_build_menus_filters_by_permission():
    menus = rbac.build_menus(["admin.dashboard"])
    paths = [i["path"] for g in menus for i in g["items"]]
    assert paths == ["/admin/dashboard"]
    assert menus[0]["group"] == "问答与质量"


def test_build_menus_drops_empty_groups():
    """空组不下发：侧栏里只出现一个分组标题却没有任何链接，是明显的渲染缺陷。"""
    menus = rbac.build_menus(["admin.dashboard"])
    assert all(g["items"] for g in menus)


def test_build_menus_admin_sees_every_menu_item():
    menus = rbac.build_menus(rbac.ALL_PERMISSIONS)
    paths = [i["path"] for g in menus for i in g["items"]]
    assert set(paths) == {m[1] for m in rbac.MENU_SPEC}


def test_build_menus_keeps_flag_badges():
    """角标（跑批 / 改配置）是既有 UI 语义，投影时不能丢。"""
    menus = rbac.build_menus(rbac.ALL_PERMISSIONS)
    flat = {i["path"]: i for g in menus for i in g["items"]}
    assert flat["/admin/eval"]["flag"] == "跑批"
    assert flat["/admin/settings"]["flag"] == "改配置"
    assert "flag" not in flat["/admin/dashboard"]


def test_auditor_menu_is_readonly_subset():
    """auditor 是「只读追溯」角色：不能出现任何可写入口。"""
    perms = rbac.expand(rbac.BUILTIN_ROLES["auditor"]["permissions"])
    paths = {i["path"] for g in rbac.build_menus(perms) for i in g["items"]}
    for forbidden in ("/admin/users", "/admin/roles", "/admin/models"):
        assert forbidden not in paths, f"auditor 不应看到 {forbidden}"
    assert "/obs/overview" in paths and "/admin/audit" in paths


def test_user_role_has_no_console_menu():
    perms = rbac.expand(rbac.BUILTIN_ROLES["user"]["permissions"])
    assert rbac.build_menus(perms) == []


@pytest.mark.parametrize("perm", sorted(rbac.ALL_PERMISSIONS))
def test_menu_paths_consistent_with_perm_routes(perm):
    """`PERM_ROUTES` 是从 MENU_SPEC 派生的，必须与 menu_paths 完全同源。"""
    have = rbac.menu_paths([perm])
    if perm in rbac.PERM_ROUTES:
        assert rbac.PERM_ROUTES[perm] in have


def test_expand_ignores_unknown():
    assert rbac.expand(["qa.use", "not.a.real.perm"]) == frozenset({"qa.use"})
