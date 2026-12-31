"""会话与审计不得外发匿名属主标识，监控详情按反馈权限投影。"""
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import monitor, runtime
from app.api.server import app
from app.auth.deps import OWNER_COOKIE, auth_store
from app.auth.store import AuthStore
from app.chat.store import ChatStore


@pytest.fixture
def session(tmp_path, monkeypatch):
    chats = ChatStore(tmp_path / "sessions.db")
    monkeypatch.setitem(runtime._state, "store", chats)
    monkeypatch.setattr(monitor, "_sessions", chats)
    monkeypatch.setattr(monitor, "get_store", lambda: None)
    client = TestClient(app)
    owner = "a_private_test_owner"
    client.cookies.set(OWNER_COOKIE, owner)
    sid = chats.create("本人的问题", owner)
    mid = chats.append_pair(sid, "问题", "答复")
    fid = chats.add_feedback(session_id=sid, message_id=mid, owner_id=owner, rating=-1, reason="wrong_article")
    assert chats.review_feedback(fid, "accepted", "u:5", revision=1, review_note="已核对")
    chats.create("其他人的问题", "u:7")
    return client, sid


def test_personal_sessions_keep_ownership_and_feedback_private(session):
    client, sid = session
    response = client.get("/api/chat/sessions")
    rows = response.json()["sessions"]
    assert [row["id"] for row in rows] == [sid]
    assert rows[0]["n"] == 2 and rows[0]["title"] == "本人的问题"
    assert "owner_id" not in rows[0] and "a_private_test_owner" not in response.text
    params = {"session_id": sid}
    messages = client.get("/api/chat/session", params=params).json()["messages"]
    assert messages[-1]["feedback"]["review_note"] == "已核对"
    assert TestClient(app).get("/api/chat/session", params=params).status_code == 404


def test_monitor_sessions_hide_owner_after_rollup(session, admin_client, monkeypatch):
    _, sid = session
    obs = SimpleNamespace(sessions_rollup=lambda: {sid: {"tokens": 42, "owner_id": "internal"}})
    monkeypatch.setattr(monitor, "get_store", lambda: obs)
    response = admin_client.get("/api/monitor/sessions")
    data = response.json()
    assert data["total"] == 2
    assert all("owner_id" not in row for row in data["items"])
    assert "a_private_test_owner" not in response.text and "u:7" not in response.text
    assert next(row for row in data["items"] if row["id"] == sid)["tokens"] == 42


def test_monitor_session_checks_live_feedback_permission(session, admin_client, monkeypatch):
    _, sid = session
    path = f"/api/monitor/session/{sid}"
    permissions = {"monitor.read", "admin.feedback"}
    monkeypatch.setattr(auth_store(), "role_permissions", lambda role: frozenset(permissions))
    full = admin_client.get(path).json()
    assert full["messages"][-1]["feedback"]["review_note"] == "已核对"

    permissions.remove("admin.feedback")
    limited = admin_client.get(path).json()
    assert limited["stats"] == full["stats"]
    assert [m["content"] for m in limited["messages"]] == ["问题", "答复"]
    assert all("feedback" not in m for m in limited["messages"])
    assert "已核对" not in str(limited)

    permissions.clear()
    permissions.add("admin.feedback")
    assert admin_client.get(path).status_code == 403


def test_audit_redacts_new_and_legacy_owners_without_rewriting_history(tmp_path):
    store = AuthStore(tmp_path / "audit.db")
    legacy = "a_old_cookie"
    with closing(store._conn()) as conn, conn:
        conn.executemany(
            "INSERT INTO audit_log(ts, actor, role, action, after, result) VALUES (1, ?, ?, ?, ?, 'ok')",
            [(legacy, "anon", "access.denied", ""),
             ("u:5", "admin", "audit.query", f"action=* actor={legacy} result=* q=* hours=0")],
        )
    store.audit("safety.block", actor="a_new_cookie")
    store.audit("access.denied", actor="u:7", role="user")

    for rows in (store.recent_audit(), store.query_audit()[0]):
        assert legacy not in str(rows) and "a_new_cookie" not in str(rows)
        assert sorted(r["actor"] for r in rows) == ["anon", "anon", "u:5", "u:7"]
    assert store.query_audit(actor="anon")[1] == 2
    assert store.query_audit(actor=legacy) == ([], 0)
    assert store.query_audit(q=legacy) == ([], 0)
    assert store.query_audit(actor="u:7")[1] == 1

    store.audit("audit.query", actor="u:5", role="admin", after="actor=a_new_cookie q=a_new_cookie")
    with closing(store._conn()) as conn:
        raw = conn.execute("SELECT actor, after FROM audit_log ORDER BY id").fetchall()
        assert [r["actor"] for r in raw] == [legacy, "u:5", "anon", "u:7", "u:5"]
        assert legacy in raw[1]["after"]
        assert raw[-1]["after"] == "actor=anon q=anon"
