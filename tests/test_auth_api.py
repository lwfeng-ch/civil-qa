"""鉴权与越权隔离契约：公开端点匿名可读、管理端点未登录 401、会话归属隔离。

`anon_client` 必须是「从未登录过」的会话级客户端，所以这里任何用例都不得
在它身上调用 /api/auth/login —— 需要验证登录响应的用例改用一次性客户端。
"""
from __future__ import annotations


def test_health_is_public(anon_client):
    assert anon_client.get("/api/health").status_code == 200


def test_article_is_public(anon_client):
    r = anon_client.get("/api/article", params={"id": "《民法典》#第577条"})
    assert r.status_code == 200


def test_admin_endpoint_requires_login(anon_client):
    assert anon_client.get("/api/stats").status_code == 401
    assert anon_client.get("/api/config").status_code == 401
    assert anon_client.get("/api/monitor/status").status_code == 401


def test_login_sets_httponly_cookie():
    from fastapi.testclient import TestClient

    from app.api.server import app

    client = TestClient(app)
    r = client.post("/api/auth/login", json={"username": "admin", "password": "test-pass-123"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "civilqa_admin=" in cookie and "httponly" in cookie


def test_wrong_password_rejected(anon_client):
    r = anon_client.post("/api/auth/login", json={"username": "admin", "password": "nope"})
    assert r.status_code == 401
    assert "用户名或密码错误" in r.json()["detail"]


def test_admin_can_read_stats(admin_client):
    assert admin_client.get("/api/stats").status_code == 200


def test_me_returns_admin(admin_client):
    body = admin_client.get("/api/auth/me").json()
    assert body["user"]["role"] == "admin"


def test_chat_works_without_login(anon_client):
    r = anon_client.post("/api/chat", json={"question": "定金和订金有什么区别？", "mode": "normal"})
    assert r.status_code == 200
    assert r.json()["result"]["status"] == "passed"


def test_cannot_read_other_owner_session(anon_client):
    r1 = anon_client.post("/api/chat", json={"question": "押金不退怎么办", "mode": "normal"})
    sid = r1.json()["session_id"]

    from fastapi.testclient import TestClient

    from app.api.server import app

    stranger = TestClient(app)
    assert stranger.get("/api/chat/session", params={"session_id": sid}).status_code == 404
    assert stranger.post(
        "/api/chat", json={"question": "继续", "session_id": sid, "mode": "normal"}
    ).status_code == 404


def test_sessions_list_is_scoped(anon_client):
    anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"})
    from fastapi.testclient import TestClient

    from app.api.server import app

    stranger = TestClient(app)
    assert stranger.get("/api/chat/sessions").json()["sessions"] == []


def test_session_title_is_masked(anon_client):
    """标题会显示在会话列表里，必须与消息正文同样脱敏。"""
    from app.api.runtime import store

    r = anon_client.post(
        "/api/chat", json={"question": "我手机号13800138000，押金能要回来吗", "mode": "normal"}
    )
    sid = r.json()["session_id"]
    title = [s for s in store().recent(500) if s["id"] == sid][0]["title"]
    assert "13800138000" not in title
    assert "[手机号]" in title

# 本模块整体依赖真实语料索引与语料库（`data/index/*` 被 gitignore，可由
# `python -m app.cli ingest` 重建）：干净克隆里缺 articles.jsonl / corpus.db，
# 走检索或条文查询的用例会抛 FileNotFoundError / sqlite3.OperationalError。
# 那不是「契约被破坏」而是「环境缺前置」——契约违规必须红，环境缺前置应 skip。
# 故整模块声明 index_ready：无索引时 skip，有索引时照常全跑（本地与 CI 一致）。
import pytest
pytestmark = pytest.mark.usefixtures("index_ready")
