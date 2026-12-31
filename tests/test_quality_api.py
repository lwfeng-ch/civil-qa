"""质量看板 / 成本 / 用量接口。

观测库在 conftest 里被 CIVIL_QA_OBS=0 关闭，因此：
  - 不可用分支直接用例（enabled=False）；
  - 聚合分支用 tmp 库 + monkeypatch runtime.cfg().observability，绝不指向 data/observability.db。
"""
import sqlite3
import time

from app.api import runtime

OBS_SCHEMA = """
CREATE TABLE obs_traces (
    id TEXT PRIMARY KEY, name TEXT DEFAULT '', kind TEXT DEFAULT 'qa',
    status TEXT DEFAULT 'running', session_id TEXT, question TEXT, answer TEXT,
    model TEXT, provider TEXT, started_at REAL NOT NULL, ended_at REAL,
    latency_ms INTEGER DEFAULT 0, rounds INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
    tokens INTEGER DEFAULT 0, tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
    citations INTEGER DEFAULT 0, external_calls INTEGER DEFAULT 0, errors INTEGER DEFAULT 0,
    gate TEXT, error TEXT, checks TEXT, tags TEXT, meta TEXT
);
"""


def _make_obs_db(path, rows):
    conn = sqlite3.connect(path)
    conn.executescript(OBS_SCHEMA)
    for tid, status, gate, lat, att, tin, tout in rows:
        conn.execute(
            "INSERT INTO obs_traces(id,status,gate,started_at,latency_ms,rounds,attempts,tokens_in,tokens_out)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, status, gate, time.time() - 60, lat, 2, att, tin, tout),
        )
    conn.commit()
    conn.close()


def test_quality_unavailable_when_obs_disabled(admin_client, monkeypatch):
    monkeypatch.setattr(runtime.cfg().observability, "enabled", False)
    r = admin_client.get("/api/monitor/quality")
    assert r.status_code == 200
    assert r.json()["available"] is False


def test_quality_counts(admin_client, tmp_path, monkeypatch):
    db = tmp_path / "obs.db"
    _make_obs_db(
        db,
        [
            ("t1", "passed", None, 1000, 0, 100, 50),
            ("t2", "degraded", "llm_breaker", 3000, 1, 0, 0),
            ("t3", "give_up", "no_progress", 2000, 0, 200, 80),
            # 未结束的 trace 不得进入统计：延迟与 token 都是半成品
            ("t4", "running", None, 0, 0, 10, 0),
        ],
    )

    monkeypatch.setattr(runtime.cfg().observability, "enabled", True)
    monkeypatch.setattr(runtime.cfg().observability, "db_path", str(db))

    body = admin_client.get("/api/monitor/quality?hours=24").json()
    assert body["available"] is True
    assert body["total"] == 3              # 排除 running
    assert body["running"] == 1
    assert body["status"]["passed"] == 1
    assert body["status"]["degraded"] == 1
    assert body["degrade_rate"] == 0.3333
    assert body["error_rate"] == 0.0
    assert body["gate"]["llm_breaker"] == 1
    assert body["retry_rate"] == 0.0  # 一次交卷，未发生再次提交
    assert body["latency_ms"]["p95"] >= body["latency_ms"]["p50"]
    assert body["tokens"] == {"in": 300, "out": 130}


def test_retry_requires_a_second_submission(admin_client, tmp_path, monkeypatch):
    db = tmp_path / "obs.db"
    _make_obs_db(db, [
        ("a", "passed", None, 10, 1, 0, 0),
        ("b", "passed", None, 10, 1, 0, 0),
        ("c", "passed", None, 10, 2, 0, 0),
        ("d", "running", None, 10, 3, 0, 0),
    ])
    monkeypatch.setattr(runtime.cfg().observability, "enabled", True)
    monkeypatch.setattr(runtime.cfg().observability, "db_path", str(db))
    body = admin_client.get("/api/monitor/quality").json()
    assert body["retry_rate"] == 0.3333
    assert body["retry_count"] == 1 and body["retry_rate_denominator"] == 3
    assert body["total"] == 3 and body["running"] == 1


def test_empty_window_has_no_fabricated_denominators(admin_client, tmp_path, monkeypatch):
    db = tmp_path / "obs.db"
    _make_obs_db(db, [])
    monkeypatch.setattr(runtime.cfg().observability, "enabled", True)
    monkeypatch.setattr(runtime.cfg().observability, "db_path", str(db))
    body = admin_client.get("/api/monitor/quality").json()
    assert body["retry_rate"] == body["degrade_rate"] == 0
    assert body["retry_count"] == body["retry_rate_denominator"] == body["degrade_rate_denominator"] == 0


def test_degrade_rate_excludes_breaker_error(admin_client, tmp_path, monkeypatch):
    """熔断中断的根 trace（error 且无 gate）不计入降级率分母，只体现在 error_rate。"""
    db = tmp_path / "obs.db"
    _make_obs_db(
        db,
        [
            ("t1", "degraded", "llm_breaker", 1000, 0, 0, 0),
            ("t2", "error", None, 500, 0, 0, 0),
            ("t3", "error", None, 500, 0, 0, 0),
        ],
    )
    monkeypatch.setattr(runtime.cfg().observability, "enabled", True)
    monkeypatch.setattr(runtime.cfg().observability, "db_path", str(db))

    body = admin_client.get("/api/monitor/quality").json()
    assert body["total"] == 3
    assert body["degrade_rate"] == 1.0     # 1 / (3 - 2)
    assert body["degrade_rate_denominator"] == 1
    assert body["retry_rate_denominator"] == 3
    assert body["error_rate"] == 0.6667    # 2 / 3


def test_cost_zero_when_unpriced(admin_client):
    body = admin_client.get("/api/monitor/cost").json()
    assert body["currency"] == "CNY"
    if body.get("available"):
        assert body["priced"] is False
        assert body["total"] == 0


def test_quality_requires_admin(anon_client):
    assert anon_client.get("/api/monitor/quality").status_code == 401


def test_usage_self_and_admin_scope(admin_client, anon_client, tmp_path, monkeypatch):
    from app.api import quality
    from app.auth.deps import OWNER_COOKIE
    from app.auth.store import AuthStore

    usages = AuthStore(tmp_path / "usage.db")
    monkeypatch.setattr(quality, "auth_store", lambda: usages)
    mine = anon_client.get("/api/usage").json()
    assert mine["owner_id"] == "anon"
    assert anon_client.cookies.get(OWNER_COOKIE) not in str(mine)
    assert set(mine) >= {"owner_id", "day", "requests", "tokens", "currency"}
    assert mine["requests"] >= 0 and mine["tokens"] >= 0

    # 匿名主体手工传 owner 也只能看到自己，不能越权读他人
    usages.bump_usage("a_deadbeef", requests=1, tokens=5)
    assert anon_client.get("/api/usage", params={"owner": "a_deadbeef"}).json() == mine

    # 管理员不带 owner：全站汇总
    all_site = admin_client.get("/api/usage").json()
    assert all_site["owner_id"] == "*"
    assert all_site["requests"] >= mine["requests"]

    # 管理员带 owner：查指定主体
    selected = admin_client.get("/api/usage", params={"owner": "a_deadbeef"}).json()
    assert selected["owner_id"] == "anon" and "a_deadbeef" not in str(selected)
    assert selected["requests"] == 1 and selected["tokens"] == 5
    assert admin_client.get("/api/usage", params={"owner": "u:7"}).json()["owner_id"] == "u:7"
