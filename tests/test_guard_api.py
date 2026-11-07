"""运营闸门在 API 层的接线：限流（owner + IP）、日配额、熔断降级。

闸门默认在 conftest 里关闭，本文件的用例必须显式打开；
用例结束要把 cfg.guard 还原并 reset_guard()，否则会污染后续用例的额度与桶状态。
"""
from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.api import runtime
from app.api.server import app
from app.auth.deps import auth_store
from app.guard import breaker, reset_guard

_QUESTION = "定金和订金有什么区别？"


@pytest.fixture(autouse=True)
def _clean_guard():
    g = runtime.cfg().guard
    snapshot = replace(g)
    reset_guard()
    auth_store().reset_usage()
    yield
    for field in snapshot.__dataclass_fields__:
        setattr(g, field, getattr(snapshot, field))
    reset_guard()
    auth_store().reset_usage()


def _set_guard(**kw):
    g = runtime.cfg().guard
    for k, v in kw.items():
        setattr(g, k, v)
    # conftest 里 CIVIL_QA_GUARD=0，用例必须显式打开闸门
    g.enabled = kw.get("enabled", True)
    reset_guard()


def _chat(client: TestClient, question: str = _QUESTION, mode: str = "normal"):
    return client.post("/api/chat", json={"question": question, "mode": mode})


def test_rate_limit_returns_429(anon_client, index_ready):
    _set_guard(rpm=1, burst=1, ip_rpm=1000, ip_burst=1000, daily_requests=1000, daily_tokens=10**9)

    assert _chat(anon_client).status_code == 200
    r = _chat(anon_client)
    assert r.status_code == 429
    assert "频繁" in r.json()["detail"]


def test_ip_bucket_stops_cookie_rotation(anon_client, index_ready):
    """换 Cookie 只是换了 owner，IP 桶仍然要拦住。"""
    _set_guard(rpm=1000, burst=1000, ip_rpm=1, ip_burst=1, daily_requests=1000, daily_tokens=10**9)

    assert _chat(anon_client).status_code == 200
    fresh = TestClient(app)
    r = _chat(fresh)
    # 具体是 owner 桶还是 IP 桶由实现决定，这里只断言「换了身份也进不来」
    assert r.status_code == 429


def test_daily_quota_blocks(anon_client, index_ready):
    _set_guard(rpm=1000, burst=1000, ip_rpm=1000, ip_burst=1000, daily_requests=1, daily_tokens=10**9)

    assert _chat(anon_client).status_code == 200
    r = _chat(anon_client)
    assert r.status_code == 429
    assert "额度" in r.json()["detail"]


def test_stream_rate_limit_is_visible_in_sse(anon_client, index_ready):
    _set_guard(rpm=1, burst=1, ip_rpm=1000, ip_burst=1000, daily_requests=1000, daily_tokens=10**9)
    params = {"question": _QUESTION, "mode": "normal"}

    anon_client.get("/api/chat/stream", params=params)
    with anon_client.stream("GET", "/api/chat/stream", params=params) as r:
        assert r.status_code == 200
        body = "".join(chunk for chunk in r.iter_text())
    assert "rate_limited" in body


def test_degraded_when_breaker_open(anon_client, index_ready):
    _set_guard(rpm=1000, burst=1000, ip_rpm=1000, ip_burst=1000, daily_requests=1000, daily_tokens=10**9)
    b = breaker()
    for _ in range(5):
        b.before()
        b.record(False)
    assert b.state == "open"

    r = _chat(anon_client, "房东不退押金怎么办", mode="auto")
    assert r.status_code == 200
    body = r.json()["result"]
    assert body["status"] == "degraded"
    assert body["gate"] == "llm_breaker"
    assert len(body["citations"]) >= 1


def test_guard_disabled_allows_everything(anon_client, index_ready):
    _set_guard(enabled=False, rpm=1, burst=1, daily_requests=1)

    for _ in range(3):
        assert _chat(anon_client).status_code == 200
