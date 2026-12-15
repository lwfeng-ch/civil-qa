"""注册、登录、会话管理、改密、权限点判定、审计、错误响应形状的端到端契约。

本文件守的是**用户可见行为**，不是内部实现：每个用例都通过 HTTP 走完整链路，
断言的是状态码、响应体形状与审计行——这些是运维/前端真正依赖的东西。

隔离纪律（沿用 tests/conftest.py 的既有做法）：
- `CIVIL_QA_AUTH_DB` 已指向 `tests/_tmp/auth-<pid>.db`；
- 注册类用例会新建账号，因此**不得**复用 session 级 `admin_client` 去注册，
  否则用例之间会因用户名冲突互相影响。需要新身份的用例一律自建 `TestClient`。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

PWD = "test-pass-123"


@pytest.fixture(scope="module")
def app_client():
    """模块级客户端：只用于不需要「全新会话」的请求（如读公开端点）。"""
    from app.api.server import app

    return TestClient(app)


@pytest.fixture()
def fresh_client():
    """一次性客户端：每个用例一个独立 Cookie 罐，用于注册/登录/会话类用例。"""
    from app.api.server import app

    return TestClient(app)


@pytest.fixture(scope="module")
def alice_login(app_client):
    """建一个普通用户并返回其登录响应；模块内复用，避免重复 scrypt（约 16 MiB/次）。"""
    from app.auth.deps import auth_store

    store = auth_store()
    if store.get_by_username("alice_e2e") is None:
        store.create_user("alice_e2e", PWD, role="user", display_name="爱丽丝")
    from app.api.server import app

    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": "alice_e2e", "password": PWD})
    assert r.status_code == 200, r.text
    return c, r


# ---------------------------------------------------------------- 注册


def test_register_creates_user_and_logs_in(fresh_client):
    r = fresh_client.post(
        "/api/auth/register",
        json={"username": "reg_user_1", "password": "goodpass123", "display_name": "注册用户"},
    )
    # 已存在则 409——同一进程重复跑同一用例时不能红
    if r.status_code == 409:
        # 同进程重复跑同一用例时 skip 而不是红：注册成功路径已由首次运行覆盖。
        # **不在这里清理用户**——那会让「注册成功后用户名被占用」这条语义失去验证对象。
        pytest.skip("该用户名已被本进程早前的运行创建（注册成功路径已由首次运行覆盖）")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["user"]["username"] == "reg_user_1"
    assert body["user"]["role"] == "user", "注册默认角色必须是非管理角色"
    assert body["user"]["display_name"] == "注册用户"
    # 注册即登录：Cookie 已设置，随后 /me 可用
    assert "civilqa_admin=" in r.headers.get("set-cookie", "").lower()
    me = fresh_client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["username"] == "reg_user_1"


def test_register_duplicate_username_conflicts(fresh_client):
    from app.auth.deps import auth_store

    if auth_store().get_by_username("dup_user") is None:
        auth_store().create_user("dup_user", PWD, role="user")
    r = fresh_client.post(
        "/api/auth/register", json={"username": "dup_user", "password": "goodpass123"}
    )
    assert r.status_code == 409
    assert r.json()["code"] == "auth.username.taken"


@pytest.mark.parametrize(
    "username,code",
    [
        ("ab", "auth.username.invalid"),          # 太短
        ("1abc", "auth.username.invalid"),        # 数字开头
        ("has space", "auth.username.invalid"),   # 含空格
        ("中文用户", "auth.username.invalid"),     # 非 ASCII
    ],
)
def test_register_rejects_bad_username(fresh_client, username, code):
    r = fresh_client.post(
        "/api/auth/register", json={"username": username, "password": "goodpass123"}
    )
    assert r.status_code == 400
    assert r.json()["code"] == code


@pytest.mark.parametrize("password", ["short", "aaaaaaaa"])
def test_register_rejects_weak_password(fresh_client, password):
    r = fresh_client.post(
        "/api/auth/register", json={"username": "weak_pwd_user", "password": password}
    )
    assert r.status_code == 400
    assert r.json()["code"] == "auth.password.weak"


def test_register_can_be_disabled(fresh_client, monkeypatch):
    """关掉开关必须 403，而不是「注册了但角色是空的」之类中间态。"""
    from app.api.runtime import cfg

    monkeypatch.setattr(cfg().auth, "allow_register", False)
    r = fresh_client.post(
        "/api/auth/register", json={"username": "blocked_reg", "password": "goodpass123"}
    )
    assert r.status_code == 403
    assert r.json()["code"] == "auth.register.disabled"


def test_register_response_has_permissions_and_menus(fresh_client):
    body = fresh_client.post(
        "/api/auth/register", json={"username": "menu_user", "password": "goodpass123"}
    )
    if body.status_code == 409:
        # 已存在时改走登录，仍然验证同一件事（响应形状），而不是 skip 掉
        body = fresh_client.post(
            "/api/auth/login", json={"username": "menu_user", "password": "goodpass123"}
        )
    assert body.status_code in (200, 201), body.text
    user = body.json()["user"]
    assert "qa.use" in user["permissions"]
    # 普通用户没有控制台权限点 → 菜单为空（不是「有组无项」）
    assert user["menus"] == []


# ---------------------------------------------------------------- 登录 / me


def test_login_returns_full_identity(fresh_client):
    from app.auth.deps import auth_store

    if auth_store().get_by_username("login_full") is None:
        auth_store().create_user("login_full", PWD, role="user")
    r = fresh_client.post("/api/auth/login", json={"username": "login_full", "password": PWD})
    assert r.status_code == 200
    user = r.json()["user"]
    for key in ("id", "username", "role", "display_name", "permissions", "menus"):
        assert key in user, f"登录响应缺少 {key}"
    assert "qa.history" in user["permissions"]


def test_login_error_shape_unchanged(fresh_client):
    """既有契约：`detail` 是「用户名或密码错误」字符串，前端直接显示它。"""
    r = fresh_client.post("/api/auth/login", json={"username": "nobody_here", "password": "x"})
    assert r.status_code == 401
    assert "用户名或密码错误" in r.json()["detail"]
    assert r.json()["code"] == "auth.required"
    assert len(r.json()["request_id"]) >= 8


def test_me_requires_login(anon_client):
    r = anon_client.get("/api/auth/me")
    assert r.status_code == 401
    assert r.json()["code"] == "auth.required"


def test_admin_me_exposes_all_permissions(admin_client):
    from app.auth.rbac import ALL_PERMISSIONS

    body = admin_client.get("/api/auth/me").json()["user"]
    assert body["role"] == "admin"
    assert set(body["permissions"]) == set(ALL_PERMISSIONS)
    # 超级角色的权限是读取侧不变量：必须是全量，而不是表里存的旧副本
    assert len(body["permissions"]) == len(ALL_PERMISSIONS)


def test_admin_menu_has_all_three_groups(admin_client):
    menus = admin_client.get("/api/auth/me").json()["user"]["menus"]
    groups = [g["group"] for g in menus]
    assert groups == ["问答与质量", "监控平台", "身份与审计"]
    paths = {i["path"] for g in menus for i in g["items"]}
    assert "/admin/users" in paths and "/admin/audit" in paths and "/obs/overview" in paths


# ---------------------------------------------------------------- 权限点判定


def test_plain_user_cannot_read_admin_endpoints(alice_login):
    client, _ = alice_login
    for path in ("/api/stats", "/api/config", "/api/users", "/api/roles", "/api/audit"):
        r = client.get(path)
        assert r.status_code == 403, f"{path} 应对普通用户 403，实际 {r.status_code}"
        assert r.json()["code"] == "auth.forbidden"


def test_plain_user_cannot_read_monitor(alice_login):
    client, _ = alice_login
    r = client.get("/api/monitor/overview")
    assert r.status_code == 403
    assert r.json()["code"] == "auth.forbidden"


def test_permission_change_takes_effect_immediately(alice_login):
    """改授权后**不重新登录**就要生效——这是「不缓存」这个决定的验收条件。"""
    client, _ = alice_login
    from app.auth.deps import auth_store

    store = auth_store()
    before = store.role_permissions("user")
    assert "monitor.read" not in before
    try:
        store.update_role("user", permissions=sorted(before | {"monitor.read"}))
        # 同一个客户端、同一个 Cookie，立刻通过鉴权。
        # 期望 200 或 503：测试环境 CIVIL_QA_OBS=0 关闭了观测层，503 是「鉴权通过但
        # 数据源未启用」，与 403 有本质区别——用 403 排除法而不是钉死 200。
        assert client.get("/api/monitor/overview").status_code != 403
    finally:
        store.update_role("user", permissions=sorted(before))
    assert client.get("/api/monitor/overview").status_code == 403


def test_auditor_role_can_read_monitor_but_not_users(admin_client):
    """auditor 是「只读追溯」：能看监控与审计，不能管用户/角色/配置。"""
    from app.api.server import app
    from app.auth.deps import auth_store

    store = auth_store()
    if store.get_by_username("auditor_e2e") is None:
        store.create_user("auditor_e2e", PWD, role="auditor")
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "auditor_e2e", "password": PWD}).status_code == 200

    assert c.get("/api/monitor/overview").status_code in (200, 503), "观测层关闭时是 503，不是 403"
    assert c.get("/api/audit").status_code == 200
    assert c.get("/api/config").status_code == 200
    for path in ("/api/users", "/api/roles", "/api/models"):
        r = c.get(path)
        assert r.status_code == 403, f"auditor 不应能访问 {path}"
    # 写配置必须被拒（admin.config.write 不在 auditor 权限里）
    r = c.put("/api/config", json={"patch": {"loop.max_turns": 9}, "persist": False})
    assert r.status_code == 403
    assert r.json()["code"] == "auth.forbidden"


def test_denied_access_is_audited_with_permission(fresh_client):
    """越权访问必须留痕，且审计里能看出缺的是哪个权限点。"""
    from app.auth.deps import auth_store

    store = auth_store()
    if store.get_by_username("deny_e2e") is None:
        store.create_user("deny_e2e", PWD, role="user")
    from app.api.server import app

    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "deny_e2e", "password": PWD}).status_code == 200
    c.get("/api/users")
    rows = [r for r in store.recent_audit(300) if r["action"] == "access.denied"]
    assert rows, "越权访问没有写审计"
    assert any("admin.users" in (r["after"] or "") for r in rows), (
        "审计未记录缺失的权限点，运维无法据此判断该授什么权"
    )


# ---------------------------------------------------------------- 会话管理


def test_session_list_and_revoke(fresh_client):
    from app.api.server import app
    from app.auth.deps import auth_store

    store = auth_store()
    if store.get_by_username("sess_e2e") is None:
        store.create_user("sess_e2e", PWD, role="user")

    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "sess_e2e", "password": PWD}).status_code == 200
    items = c.get("/api/auth/sessions").json()["items"]
    assert len(items) >= 1
    cur = [i for i in items if i["current"]]
    assert len(cur) == 1, "必须且只能有一个当前会话"
    # session_key 是摘要前缀，不是 token 本身
    assert len(cur[0]["session_key"]) == 16

    # 再登录一次产生第二个会话，然后撤销它
    c2 = TestClient(app)
    assert c2.post("/api/auth/login", json={"username": "sess_e2e", "password": PWD}).status_code == 200
    items = c.get("/api/auth/sessions").json()["items"]
    assert len(items) >= 2
    other = next(i for i in items if not i["current"])
    assert c.delete(f"/api/auth/sessions/{other['session_key']}").status_code == 200
    # 被撤销的设备立刻失效
    assert c2.get("/api/auth/me").status_code == 401


def test_cannot_revoke_others_session(fresh_client, alice_login):
    """按 key 撤销只能作用于本人：别人的 key 一律 404（不泄露存在性）。"""
    client_a, _ = alice_login
    a_items = client_a.get("/api/auth/sessions").json()["items"]
    a_key = a_items[0]["session_key"]

    from app.api.server import app
    from app.auth.deps import auth_store

    if auth_store().get_by_username("other_e2e") is None:
        auth_store().create_user("other_e2e", PWD, role="user")
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "other_e2e", "password": PWD}).status_code == 200
    assert c.delete(f"/api/auth/sessions/{a_key}").status_code == 404
    # alice 的会话仍然有效
    assert client_a.get("/api/auth/me").status_code == 200


def test_logout_revokes_session(fresh_client):
    from app.api.server import app
    from app.auth.deps import auth_store

    if auth_store().get_by_username("logout_e2e") is None:
        auth_store().create_user("logout_e2e", PWD, role="user")
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "logout_e2e", "password": PWD}).status_code == 200
    assert c.get("/api/auth/me").status_code == 200
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/auth/me").status_code == 401


def test_revoked_session_row_is_kept_for_audit(fresh_client):
    """撤销后行仍在（revoked_at 非空），这样才答得出「何时被下线」。"""
    from app.api.server import app
    from app.auth.deps import auth_store
    from app.auth.store import _hash_token

    if auth_store().get_by_username("keeprow_e2e") is None:
        auth_store().create_user("keeprow_e2e", PWD, role="user")
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": "keeprow_e2e", "password": PWD})
    assert r.status_code == 200
    token = r.cookies.get("civilqa_admin")
    assert token
    before = auth_store()._conn().execute(
        "SELECT COUNT(*) c FROM admin_sessions WHERE token_hash=?", (_hash_token(token),)
    ).fetchone()["c"]
    assert before == 1
    c.post("/api/auth/logout")
    row = auth_store()._conn().execute(
        "SELECT revoked_at FROM admin_sessions WHERE token_hash=?", (_hash_token(token),)
    ).fetchone()
    assert row is not None, "撤销不得物理删除会话行（审计要能关联）"
    assert row["revoked_at"] is not None


def test_max_sessions_per_user_kicks_oldest(admin_client):
    from app.api.server import app
    from app.auth.deps import auth_store
    from app.api.runtime import cfg

    store = auth_store()
    if store.get_by_username("many_e2e") is None:
        store.create_user("many_e2e", PWD, role="user")
    old = int(cfg().auth.max_sessions_per_user)
    cfg().auth.max_sessions_per_user = 2
    try:
        clients = []
        for _ in range(4):
            c = TestClient(app)
            assert c.post("/api/auth/login", json={"username": "many_e2e", "password": PWD}).status_code == 200
            clients.append(c)
        # 只有最近 2 个还活着
        alive = sum(1 for c in clients if c.get("/api/auth/me").status_code == 200)
        assert alive == 2, f"并发上限 2 时应有 2 个存活会话，实际 {alive}"
    finally:
        cfg().auth.max_sessions_per_user = old


# ---------------------------------------------------------------- 改密


def test_change_password_revokes_other_sessions(admin_client):
    from app.api.server import app
    from app.auth.deps import auth_store

    store = auth_store()
    if store.get_by_username("chpwd_e2e") is None:
        store.create_user("chpwd_e2e", PWD, role="user")
    a = TestClient(app)
    b = TestClient(app)
    assert a.post("/api/auth/login", json={"username": "chpwd_e2e", "password": PWD}).status_code == 200
    assert b.post("/api/auth/login", json={"username": "chpwd_e2e", "password": PWD}).status_code == 200

    r = a.post("/api/auth/password", json={"old_password": PWD, "new_password": "brandnew123"})
    assert r.status_code == 200, r.text
    assert r.json()["revoked_sessions"] >= 1
    # 当前会话保留，另一个被踢
    assert a.get("/api/auth/me").status_code == 200
    assert b.get("/api/auth/me").status_code == 401
    # 新密码可登录，旧密码不可
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "chpwd_e2e", "password": "brandnew123"}).status_code == 200
    assert c.post("/api/auth/login", json={"username": "chpwd_e2e", "password": PWD}).status_code == 401


def test_change_password_requires_correct_old(admin_client):
    from app.api.server import app
    from app.auth.deps import auth_store

    if auth_store().get_by_username("chpwd2_e2e") is None:
        auth_store().create_user("chpwd2_e2e", PWD, role="user")
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "chpwd2_e2e", "password": PWD}).status_code == 200
    r = c.post("/api/auth/password", json={"old_password": "wrong-old", "new_password": "brandnew123"})
    assert r.status_code == 400
    assert r.json()["code"] == "auth.password.mismatch"


def test_change_password_rejects_same_password(admin_client):
    from app.api.server import app
    from app.auth.deps import auth_store

    if auth_store().get_by_username("chpwd3_e2e") is None:
        auth_store().create_user("chpwd3_e2e", PWD, role="user")
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "chpwd3_e2e", "password": PWD}).status_code == 200
    r = c.post("/api/auth/password", json={"old_password": PWD, "new_password": PWD})
    assert r.status_code == 400
    assert r.json()["code"] == "auth.password.same"


# ---------------------------------------------------------------- 错误响应形状


def test_401_shape(anon_client):
    r = anon_client.get("/api/auth/me")
    body = r.json()
    assert set(body) >= {"detail", "code", "request_id"}
    assert isinstance(body["detail"], str)
    assert r.headers.get("X-Request-ID")


def test_403_shape(alice_login):
    client, _ = alice_login
    body = client.get("/api/users").json()
    assert body["code"] == "auth.forbidden"
    assert body["detail"] == "无权限"


def test_404_shape(admin_client):
    r = admin_client.get("/api/trace", params={"session": "no-such-session-xyz"})
    assert r.status_code == 404
    body = r.json()
    assert body["code"] == "not_found"
    assert body["request_id"]


def test_422_shape_has_code_and_detail_list(admin_client):
    """货真价实的 422：缺必填字段。detail 必须是 list（FastAPI 既有形状）。"""
    r = admin_client.post("/api/users", json={"username": "x"})
    assert r.status_code == 422, r.text
    body = r.json()
    assert isinstance(body["detail"], list), "422 的 detail 必须是结构化的列表"
    assert body["code"] == "request.invalid"
    assert body["request_id"]


def test_405_shape(admin_client):
    """方法不允许是框架层抛的 starlette.HTTPException，必须也有 code。"""
    r = admin_client.delete("/api/health")
    assert r.status_code == 405
    body = r.json()
    assert body["code"] == "method.not_allowed"
    assert body["request_id"]


def test_unknown_api_path_404(admin_client):
    r = admin_client.get("/api/definitely-not-a-route")
    assert r.status_code == 404
    assert r.json()["code"] in {"not_found", "http.error"}


def test_request_id_is_echoed_when_client_supplies_it(anon_client):
    rid = "client-supplied-req-001"
    r = anon_client.get("/api/health", headers={"X-Request-ID": rid})
    assert r.status_code == 200
    assert r.headers.get("X-Request-ID") == rid


def test_request_id_generated_when_absent(anon_client):
    r = anon_client.get("/api/health")
    rid = r.headers.get("X-Request-ID")
    assert rid and len(rid) == 32


def test_bad_request_id_is_replaced(anon_client):
    """非法 request id 不得原样回写（会污染日志与响应头）。"""
    r = anon_client.get("/api/health", headers={"X-Request-ID": "bad id!\n"})
    rid = r.headers.get("X-Request-ID")
    assert rid and rid != "bad id!\n" and len(rid) == 32


# ---------------------------------------------------------------- 审计查询


def test_audit_endpoint_filters_and_paginates(admin_client):
    body = admin_client.get("/api/audit", params={"size": 5, "page": 1}).json()
    assert set(body) >= {"items", "total", "page", "size"}
    assert len(body["items"]) <= 5
    assert body["total"] >= len(body["items"])


def test_audit_filter_by_action(admin_client):
    body = admin_client.get("/api/audit", params={"action": "auth.login.success"}).json()
    assert all(i["action"] == "auth.login.success" for i in body["items"])


def test_audit_actor_is_exact_match(admin_client):
    from app.auth.deps import auth_store

    store = auth_store()
    if store.get_by_username("auditactor_e2e") is None:
        store.create_user("auditactor_e2e", PWD, role="user")
    from app.api.server import app

    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "auditactor_e2e", "password": PWD}).status_code == 200
    # u:1 不应匹配到 u:12 之类
    body = admin_client.get("/api/audit", params={"actor": "u:1"}).json()
    assert all(i["actor"] == "u:1" for i in body["items"])


def test_audit_query_is_itself_audited(admin_client):
    """看审计本身要留痕（否则可翻查他人 IP 而不留记录）。"""
    from app.auth.deps import auth_store

    admin_client.get("/api/audit", params={"action": "noop.never"})
    rows = [r for r in auth_store().recent_audit(400) if r["action"] == "audit.query"]
    assert rows, "审计查询未留痕"


def test_audit_actions_list(admin_client):
    body = admin_client.get("/api/audit/actions").json()
    assert "items" in body
    names = {i["action"] for i in body["items"]}
    assert "auth.login.success" in names


def test_audit_never_leaks_secrets(admin_client):
    """审计里永不出现密钥/密码的真实值（红线，见接口契约 §5）。"""
    body = admin_client.get("/api/audit", params={"size": 200}).json()
    for row in body["items"]:
        blob = f"{row.get('before') or ''}{row.get('after') or ''}"
        assert "scrypt$" not in blob, "审计泄漏了密码哈希"
        assert "ATTACKER-KEY" not in blob, "审计泄漏了 api_key"
