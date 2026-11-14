def test_health(anon_client):
    r = anon_client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_stats(admin_client):
    r = admin_client.get("/api/stats")
    assert r.status_code == 200
    total = r.json()["total"]
    # 不写死 1260：语料已扩为「民法典 + 6 部单行法」（2191 条），写死具体数字会在
    # 每次扩语料时变红，且掩盖断言真正想守的东西。这里只守两件：
    #   1) 民法典 1260 条仍在（下限，防 ingest 漏掉主法）；
    #   2) 与 /api/articles 的分页 total 同源——见 test_articles_pagination。
    assert total >= 1260


def test_articles_pagination(admin_client):
    stats_total = admin_client.get("/api/stats").json()["total"]
    r = admin_client.get("/api/articles?page=1&size=5")
    body = r.json()
    # 同源核对：分页的 total 与 /api/stats 必须指向同一份语料。
    # 这比断言某个具体条数更强——扩语料、换索引重建都不会误红，但「两个端点
    # 读的不是同一份库」一定红。
    assert body["total"] == stats_total
    assert len(body["items"]) == 5


def test_article_detail(admin_client):
    r = admin_client.get("/api/article", params={"id": "《民法典》#第577条"})
    assert r.status_code == 200
    assert "违约责任" in r.json()["text"]


def test_retrieval(admin_client):
    r = admin_client.post("/api/retrieval", json={"query": "房东不退押金怎么办？", "top_k": 5})
    body = r.json()
    assert body["intent"]["top_domain"] == "合同编"
    assert len(body["hits"]) == 5
    assert "text" in body["hits"][0]


def test_chat_multi_turn(anon_client):
    r1 = anon_client.post("/api/chat", json={"question": "定金和订金有什么区别？", "mode": "normal"})
    assert r1.status_code == 200
    sid = r1.json()["session_id"]
    assert r1.json()["result"]["status"] == "passed"

    r2 = anon_client.post("/api/chat", json={"question": "那押金呢？", "session_id": sid, "mode": "normal"})
    assert r2.json()["session_id"] == sid

    s = anon_client.get(f"/api/chat/session?session_id={sid}")
    roles = [m["role"] for m in s.json()["messages"]]
    assert roles == ["user", "assistant", "user", "assistant"]


def test_scenarios(admin_client):
    modes = [s["mode"] for s in admin_client.get("/api/scenarios").json()]
    assert "fabricate" in modes and "repealed" in modes


def test_traces(admin_client):
    r = admin_client.get("/api/traces")
    assert r.status_code == 200
    assert "sessions" in r.json()

# 本模块整体依赖真实语料索引与语料库（`data/index/*` 被 gitignore，可由
# `python -m app.cli ingest` 重建）：干净克隆里缺 articles.jsonl / corpus.db，
# 走检索或条文查询的用例会抛 FileNotFoundError / sqlite3.OperationalError。
# 那不是「契约被破坏」而是「环境缺前置」——契约违规必须红，环境缺前置应 skip。
# 故整模块声明 index_ready：无索引时 skip，有索引时照常全跑（本地与 CI 一致）。
import pytest
pytestmark = pytest.mark.usefixtures("index_ready")
