import json

from fastapi.testclient import TestClient

from app.api.server import app


def _ask(client):
    r = client.post("/api/chat", json={"question": "定金和订金有什么区别？", "mode": "normal"})
    assert r.status_code == 200
    body = r.json()
    return body["session_id"], body["message_id"]


def test_feedback_roundtrip(anon_client, admin_client):
    sid, mid = _ask(anon_client)

    assert anon_client.post(
        "/api/chat/feedback", json={"session_id": sid, "message_id": mid, "rating": 1}
    ).status_code == 200

    items = admin_client.get("/api/feedback?status=open").json()["items"]
    assert any(i["message_id"] == mid for i in items)


def test_feedback_rating_validation(anon_client):
    sid, mid = _ask(anon_client)
    r = anon_client.post("/api/chat/feedback", json={"session_id": sid, "message_id": mid, "rating": 0})
    assert r.status_code == 400


def test_feedback_rejects_foreign_message(anon_client):
    r = anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"})
    sid, mid = r.json()["session_id"], r.json()["message_id"]

    stranger = TestClient(app)
    assert stranger.post(
        "/api/chat/feedback", json={"session_id": sid, "message_id": mid, "rating": 1}
    ).status_code == 404


def test_feedback_rejects_user_message(anon_client):
    sid, _mid = _ask(anon_client)
    msgs = anon_client.get(f"/api/chat/session?session_id={sid}").json()["messages"]
    user_mid = next(m["message_id"] for m in msgs if m["role"] == "user")
    assert anon_client.post(
        "/api/chat/feedback", json={"session_id": sid, "message_id": user_mid, "rating": 1}
    ).status_code == 404


def test_feedback_upsert_and_export(anon_client, admin_client):
    sid, mid = _ask(anon_client)
    for rating in (1, -1):
        assert anon_client.post(
            "/api/chat/feedback",
            json={"session_id": sid, "message_id": mid, "rating": rating, "reason": "wrong_article"},
        ).status_code == 200

    items = admin_client.get("/api/feedback?status=open").json()["items"]
    matched = [i for i in items if i["message_id"] == mid]
    assert len(matched) == 1
    assert matched[0]["rating"] == -1

    fid = matched[0]["id"]
    assert admin_client.patch(f"/api/feedback/{fid}", json={"status": "accepted"}).status_code == 200
    body = admin_client.get("/api/feedback/export").text
    rows = [json.loads(line) for line in body.splitlines() if line.strip()]
    assert any(str(r["message_id"]) == str(mid) and r["question"] for r in rows)


def test_review_rejected_status(anon_client, admin_client):
    sid, mid = _ask(anon_client)
    anon_client.post("/api/chat/feedback", json={"session_id": sid, "message_id": mid, "rating": -1})
    fid = admin_client.get("/api/feedback?status=open").json()["items"][0]["id"]
    assert admin_client.patch(f"/api/feedback/{fid}", json={"status": "bogus"}).status_code == 400

# 本模块整体依赖真实语料索引：干净克隆里 `data/index/*` 被 gitignore，
# 缺索引会让 Retriever 抛 FileNotFoundError，那不是「契约被破坏」而是「环境缺前置」。
# 故整模块声明 index_ready：无索引时 skip，有索引时照常全跑。
# 注意：这条不能用于掩盖契约违规——契约违规必须红。
import pytest
pytestmark = pytest.mark.usefixtures("index_ready")
