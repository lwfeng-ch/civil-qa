import pytest
from fastapi.testclient import TestClient

from app.api.server import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_stats(client):
    r = client.get("/api/stats")
    assert r.status_code == 200
    assert r.json()["total"] == 1260


def test_articles_pagination(client):
    r = client.get("/api/articles?page=1&size=5")
    body = r.json()
    assert body["total"] == 1260
    assert len(body["items"]) == 5


def test_article_detail(client):
    r = client.get("/api/article", params={"id": "《民法典》#第577条"})
    assert r.status_code == 200
    assert "违约责任" in r.json()["text"]


def test_retrieval(client):
    r = client.post("/api/retrieval", json={"query": "房东不退押金怎么办？", "top_k": 5})
    body = r.json()
    assert body["intent"]["top_domain"] == "合同编"
    assert len(body["hits"]) == 5
    assert "text" in body["hits"][0]


def test_chat_multi_turn(client):
    r1 = client.post("/api/chat", json={"question": "定金和订金有什么区别？", "mode": "normal"})
    assert r1.status_code == 200
    sid = r1.json()["session_id"]
    assert r1.json()["result"]["status"] == "passed"

    r2 = client.post("/api/chat", json={"question": "那押金呢？", "session_id": sid, "mode": "normal"})
    assert r2.json()["session_id"] == sid

    s = client.get(f"/api/chat/session?session_id={sid}")
    roles = [m["role"] for m in s.json()["messages"]]
    assert roles == ["user", "assistant", "user", "assistant"]


def test_scenarios(client):
    modes = [s["mode"] for s in client.get("/api/scenarios").json()]
    assert "fabricate" in modes and "repealed" in modes


def test_traces(client):
    r = client.get("/api/traces")
    assert r.status_code == 200
    assert "sessions" in r.json()
