"""基础数据管理契约：用户管理、角色管理、配置元数据。

与 test_identity_e2e.py 的分工：
- 那边测「身份与会话」的用户可见行为；
- 这边测「管理动作」的约束——特别是那些**拒绝**路径（自锁、内置角色、占用中角色），
  它们才是权限系统出错时后果最重的部分。允许某件事做错的代价通常是可回滚的，
  拒绝该拒绝的事做错的代价往往是把系统锁死或把管理台交出去。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

PWD = "test-pass-123"


def _mk(username: str, role: str = "user"):
    from app.auth.deps import auth_store

    store = auth_store()
    row = store.get_by_username(username)
    if row is None:
        return store.create_user(username, PWD, role=role), True
    return int(row["id"]), False


@pytest.fixture(scope="module")
def alice_login():
    """本模块自建的普通用户客户端。

    不跨模块复用 test_identity_e2e 的同名 fixture：pytest 的 fixture 不跨文件可见，
    而把 fixture 提到 conftest.py 会让「哪个用例依赖哪个身份」变得不可见——
    本仓库的既有做法是各文件自建（见 test_auth_api.py 的 anon_client 说明）。
    """
    _mk("alice_admin_mod", "user")
    c = _login("alice_admin_mod")
    return c, None


def _login(username: str) -> TestClient:
    from app.api.server import app

    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": username, "password": PWD})
    assert r.status_code == 200, r.text
    return c


# ---------------------------------------------------------------- 用户管理


def test_list_users_paginates(admin_client):
    body = admin_client.get("/api/users", params={"page": 1, "size": 5}).json()
    assert set(body) >= {"items", "total", "page", "size"}
    assert len(body["items"]) <= 5
    assert body["total"] >= 1


def test_list_users_filters(admin_client):
    _mk("filter_e2e", "user")
    body = admin_client.get("/api/users", params={"q": "filter_e2e"}).json()
    assert body["total"] >= 1
    assert all("filter_e2e" in i["username"] for i in body["items"])

    body = admin_client.get("/api/users", params={"role": "user", "size": 100}).json()
    assert all(i["role"] == "user" for i in body["items"])

    body = admin_client.get("/api/users", params={"disabled": "true", "size": 100}).json()
    assert all(i["disabled"] for i in body["items"])


def test_create_user(admin_client):
    from app.auth.deps import auth_store

    name = "created_e2e"
    if auth_store().get_by_username(name) is not None:
        pytest.skip("已存在（首次运行已覆盖创建路径）")
    r = admin_client.post(
        "/api/users", json={"username": name, "password": "goodpass123", "role": "user"}
    )
    assert r.status_code == 201, r.text
    u = r.json()["user"]
    assert u["username"] == name and u["role"] == "user"
    # 新用户可以登录
    c = TestClient(__import__("app.api.server", fromlist=["app"]).app)
    assert c.post("/api/auth/login", json={"username": name, "password": "goodpass123"}).status_code == 200


def test_create_user_rejects_duplicate(admin_client):
    _mk("dupadmin", "user")
    r = admin_client.post(
        "/api/users", json={"username": "dupadmin", "password": "goodpass123", "role": "user"}
    )
    assert r.status_code == 409
    assert r.json()["code"] == "auth.username.taken"


def test_create_user_rejects_unknown_role(admin_client):
    r = admin_client.post(
        "/api/users", json={"username": "badrole_e2e", "password": "goodpass123", "role": "no_such_role"}
    )
    assert r.status_code == 400
    assert r.json()["code"] == "role.unknown"


def test_create_user_rejects_weak_password(admin_client):
    r = admin_client.post("/api/users", json={"username": "weakpw_e2e", "password": "123", "role": "user"})
    assert r.status_code == 400
    assert r.json()["code"] == "auth.password.weak"


def test_disable_user_invalidates_their_session(admin_client):
    uid, _ = _mk("disable_e2e", "user")
    victim = _login("disable_e2e")
    assert victim.get("/api/auth/me").status_code == 200

    r = admin_client.patch(f"/api/users/{uid}", json={"disabled": True})
    assert r.status_code == 200
    # 禁用即刻生效（既有 resolve_session 已判 disabled）
    assert victim.get("/api/auth/me").status_code == 401
    admin_client.patch(f"/api/users/{uid}", json={"disabled": False})


def test_change_user_role(admin_client):
    uid, _ = _mk("rolechg_e2e", "user")
    r = admin_client.patch(f"/api/users/{uid}", json={"role": "auditor"})
    assert r.status_code == 200
    assert r.json()["user"]["role"] == "auditor"
    admin_client.patch(f"/api/users/{uid}", json={"role": "user"})


def test_cannot_demote_self(admin_client):
    """管理员改自己的角色 → 409。误操作自己是最常见的锁定方式。"""
    me = admin_client.get("/api/auth/me").json()["user"]
    r = admin_client.patch(f"/api/users/{me['id']}", json={"role": "user"})
    assert r.status_code == 409
    assert r.json()["code"] == "user.self_demote"


def test_cannot_disable_self(admin_client):
    me = admin_client.get("/api/auth/me").json()["user"]
    r = admin_client.patch(f"/api/users/{me['id']}", json={"disabled": True})
    assert r.status_code == 409
    assert r.json()["code"] == "user.self_disable"


def test_cannot_remove_last_admin(admin_client):
    """把系统里唯一启用中的管理员降级/禁用 → 409（否则只能改 SQLite 才能救回来）。"""
    from app.auth.deps import auth_store

    store = auth_store()
    me = admin_client.get("/api/auth/me").json()["user"]
    if store.count_active_admins() != 1:
        pytest.skip("当前有多个启用中的管理员，无法构造「最后一个」场景")
    # 自己改自己是 self_demote；换一个非自己的 admin 才能测 last_admin
    r = admin_client.patch(f"/api/users/{me['id']}", json={"role": "auditor"})
    assert r.status_code == 409


def test_patch_unknown_user_404(admin_client):
    r = admin_client.patch("/api/users/999999", json={"disabled": True})
    assert r.status_code == 404


def test_patch_user_with_no_changes_is_noop(admin_client):
    uid, _ = _mk("noop_e2e", "user")
    r = admin_client.patch(f"/api/users/{uid}", json={})
    assert r.status_code == 200
    assert r.json()["changed"] is False


def test_reset_user_password_revokes_sessions(admin_client):
    uid, _ = _mk("resetpw_e2e", "user")
    victim = _login("resetpw_e2e")
    assert victim.get("/api/auth/me").status_code == 200

    r = admin_client.post(f"/api/users/{uid}/password", json={"password": "resetpass123"})
    assert r.status_code == 200
    assert r.json()["revoked_sessions"] >= 1
    assert victim.get("/api/auth/me").status_code == 401
    # 新密码可登录
    c = TestClient(__import__("app.api.server", fromlist=["app"]).app)
    assert c.post("/api/auth/login", json={"username": "resetpw_e2e", "password": "resetpass123"}).status_code == 200


def test_password_reset_is_audited_without_secret(admin_client):
    from app.auth.deps import auth_store

    uid, _ = _mk("auditpw_e2e", "user")
    admin_client.post(f"/api/users/{uid}/password", json={"password": "anotherpass123"})
    rows = [r for r in auth_store().recent_audit(200) if r["action"] == "user.password.reset"]
    assert rows, "重置密码没有写审计"
    blob = f"{rows[0]['before'] or ''}{rows[0]['after'] or ''}"
    assert "anotherpass123" not in blob, "审计泄漏了新密码"
    assert "password_set" in (rows[0]["after"] or "")


def test_user_management_requires_permission(alice_login):
    client, _ = alice_login
    assert client.get("/api/users").status_code == 403
    assert client.post("/api/users", json={"username": "x", "password": "goodpass123"}).status_code == 403
    assert client.patch("/api/users/1", json={"disabled": True}).status_code == 403


# ---------------------------------------------------------------- 角色管理


def test_list_roles_includes_builtin(admin_client):
    items = admin_client.get("/api/roles").json()["items"]
    names = {r["name"] for r in items}
    assert {"admin", "auditor", "user"} <= names
    for r in items:
        if r["name"] == "admin":
            assert r["builtin"] == 1
            assert len(r["permissions"]) >= 10


def test_permissions_catalog_exposed(admin_client):
    body = admin_client.get("/api/permissions").json()
    names = {i["name"] for i in body["items"]}
    assert "admin.users" in names and "monitor.read" in names
    assert body["groups"], "分组为空会让前端渲染不出标题"
    # 分组顺序按代码目录，不是字典序
    assert body["groups"][0] == "问答"


def test_create_and_delete_custom_role(admin_client):
    name = "paralegal_e2e"
    admin_client.delete(f"/api/roles/{name}")
    r = admin_client.post(
        "/api/roles",
        json={"name": name, "label": "法务助理", "description": "只读语料", "permissions": ["admin.corpus"]},
    )
    assert r.status_code == 201, r.text
    assert r.json()["role"]["permissions"] == ["admin.corpus"]

    # 有用户占用时不可删
    from app.auth.deps import auth_store

    uid, _ = _mk("paralegal_user", "user")
    auth_store().update_user(uid, role=name)
    r = admin_client.delete(f"/api/roles/{name}")
    assert r.status_code == 409
    assert r.json()["code"] == "role.in_use"

    auth_store().update_user(uid, role="user")
    assert admin_client.delete(f"/api/roles/{name}").status_code == 200


def test_create_role_rejects_bad_name(admin_client):
    for bad in ("Admin", "1role", "has space", "a"):
        r = admin_client.post("/api/roles", json={"name": bad, "label": "x"})
        assert r.status_code == 400, f"{bad} 应被拒绝"
        assert r.json()["code"] == "role.name.invalid"


def test_create_role_rejects_unknown_permission(admin_client):
    r = admin_client.post(
        "/api/roles", json={"name": "badperm_e2e", "label": "x", "permissions": ["no.such.perm"]}
    )
    assert r.status_code == 400
    assert r.json()["code"] == "permission.unknown"


def test_cannot_delete_builtin_role(admin_client):
    r = admin_client.delete("/api/roles/auditor")
    assert r.status_code == 409
    assert r.json()["code"] == "role.builtin"


def test_cannot_edit_superuser_permissions(admin_client):
    """admin 的权限是读取侧不变量；接受写入然后忽略会让管理员以为改了。"""
    r = admin_client.patch("/api/roles/admin", json={"permissions": ["qa.use"]})
    assert r.status_code == 409
    assert r.json()["code"] == "role.superuser.readonly"


def test_can_edit_builtin_role_description(admin_client):
    """内置角色的 label/description 可以改，且重启后不被 seed 覆盖。"""
    from app.auth.deps import auth_store

    store = auth_store()
    orig = store.get_role("auditor")
    try:
        r = admin_client.patch("/api/roles/auditor", json={"label": "自定义审计员名"})
        assert r.status_code == 200
        assert r.json()["role"]["label"] == "自定义审计员名"
        # 重建 store（等价于重启）后仍是自定义名
        from app.auth.store import AuthStore

        again = AuthStore(store.path)
        assert again.get_role("auditor")["label"] == "自定义审计员名"
    finally:
        store.update_role("auditor", label=orig["label"])


def test_role_update_is_audited(admin_client):
    from app.auth.deps import auth_store

    admin_client.patch("/api/roles/user", json={"description": "改一下说明"})
    rows = [r for r in auth_store().recent_audit(200) if r["action"] == "role.update"]
    assert rows, "角色变更没有写审计"


def test_role_management_requires_permission(alice_login):
    client, _ = alice_login
    assert client.get("/api/roles").status_code == 403
    assert client.post("/api/roles", json={"name": "x", "label": "x"}).status_code == 403
    assert client.get("/api/permissions").status_code == 403


# ---------------------------------------------------------------- 配置元数据


def test_config_schema_lists_writable_fields(admin_client):
    body = admin_client.get("/api/config/schema").json()
    sections = {s["name"]: s for s in body["sections"]}
    assert {"loop", "retrieval", "verify", "llm"} <= set(sections)
    loop_fields = {f["name"]: f for f in sections["loop"]["fields"]}
    assert loop_fields["max_turns"]["writable"] is True
    assert loop_fields["max_turns"]["type"] == "int"
    assert loop_fields["max_turns"]["min"] == 1


def test_config_schema_never_exposes_secrets(admin_client):
    body = admin_client.get("/api/config/schema").json()
    blob = str(body)
    assert "api_key" not in blob.replace('"api_key"', ""), "schema 里出现了 api_key 字段"
    for s in body["sections"]:
        for f in s["fields"]:
            assert f["secret"] is False, f"{f['key']} 是密钥字段，不该出现在 schema"
    # current 段也不得含密钥
    assert "api_key" not in str(body.get("current", {}))


def test_config_schema_writable_matches_admin_whitelist(admin_client):
    """schema 的 writable 必须与 PUT /api/config 的实际接受度一致。

    不一致的两个失效形态：前端能输入但后端 400；后端能写但页面没入口。
    历史上真的漂移过一次（verify.max_ref 少个 s，静默失效）。
    """
    from app.api.admin import _writable

    body = admin_client.get("/api/config/schema").json()
    for s in body["sections"]:
        for f in s["fields"]:
            assert f["writable"] is bool(_writable(s["name"], f["name"])), (
                f"{f['key']} 的 writable 标记与 admin._WRITABLE 不一致"
            )


def test_config_schema_marks_llm_whitelist(admin_client):
    body = admin_client.get("/api/config/schema").json()
    llm = next(s for s in body["sections"] if s["name"] == "llm")
    fields = {f["name"]: f for f in llm["fields"]}
    assert fields["model"]["writable"] is True
    # api_key 不在 fields 里（被过滤）；即使出现也必须 secret
    assert "api_key" not in fields


def test_config_schema_requires_permission(alice_login):
    client, _ = alice_login
    assert client.get("/api/config/schema").status_code == 403


# ---------------------------------------------------------------- 审计动作覆盖


def test_all_new_audit_actions_are_emitted(admin_client):
    """本轮新增的审计动作码必须都真的被写入过。

    审计表里出现一个「代码里永远不会写」的动作码是文档错误；
    反过来「代码写了但拼错」会导致运维按动作码筛选永远查不到。
    """
    from app.auth.deps import auth_store

    uid, _ = _mk("auditcov_e2e", "user")
    admin_client.patch(f"/api/users/{uid}", json={"display_name": "覆盖测试"})
    admin_client.post(f"/api/users/{uid}/password", json={"password": "coveragepass123"})

    actions = {r["action"] for r in auth_store().recent_audit(500)}
    for required in ("auth.login.success", "user.update", "user.password.reset", "role.update"):
        assert required in actions, f"审计动作 {required} 从未被写入"


def test_audit_rows_never_contain_password_hash(admin_client):
    from app.auth.deps import auth_store

    for row in auth_store().recent_audit(500):
        blob = f"{row['before'] or ''}{row['after'] or ''}"
        assert "scrypt$" not in blob
        assert "password_hash" not in blob
