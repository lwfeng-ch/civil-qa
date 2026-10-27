"""健康检查分层：liveness 恒真，readiness 只拦不可降级的依赖。

这两件事混在一个端点里，是「健康检查自己制造故障」的常见成因：
把向量检索的冷却窗算进健康判定，负载均衡就会把还能正常回答的实例踢下线。
"""
from __future__ import annotations

import pytest

from app.api import runtime


def test_health_is_liveness_only(anon_client):
    r = anon_client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "version" in body


def test_ready_shape_and_status_semantics(anon_client):
    r = anon_client.get("/api/ready")
    body = r.json()
    assert set(body["checks"]) == {
        "index_exists",
        "articles_loaded",
        "articles_complete",
        "corpus_db",
    }
    assert r.status_code in (200, 503)
    assert (r.status_code == 200) is body["ok"]


def test_ready_503_when_index_missing(anon_client, monkeypatch):
    monkeypatch.setattr(runtime.cfg().corpus, "index_dir", "nonexistent-index-dir")
    r = anon_client.get("/api/ready")
    assert r.status_code == 503
    body = r.json()
    assert body["ok"] is False
    assert body["checks"]["index_exists"] is False


def test_ready_degraded_when_articles_incomplete(anon_client, monkeypatch):
    if not runtime.cfg().index_path.exists():
        pytest.skip("本环境未建索引")
    monkeypatch.setattr(runtime.cfg().corpus, "expected_total", 10**6)
    r = anon_client.get("/api/ready")
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is True
    assert body["degraded"] is True
    assert body["checks"]["articles_complete"] is False


def test_vector_and_rerank_down_do_not_block_readiness(anon_client, monkeypatch):
    """向量/精排不可用只是降级，不得让实例被摘流。"""
    if not runtime.cfg().index_path.exists():
        pytest.skip("本环境未建索引")
    monkeypatch.setattr(runtime.cfg().retrieval, "vector_enabled", False)
    monkeypatch.setattr(runtime.cfg().retrieval, "rerank_enabled", False)
    r = anon_client.get("/api/ready")
    assert r.status_code == 200
    assert r.json()["ok"] is True
