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


def test_ready_exposes_retrieval_degraded_and_reasons(anon_client):
    """检索层降级必须出现在 readiness 顶层，不能只藏在嵌套快照里。

    跑批脚本读的是这个响应的顶层字段。降级只在深处可见时，会出现
    「看着 ok、实际在 BM25-only 跑」的沉默失效——实测掉 0.1 召回都不报错。
    """
    r = anon_client.get("/api/ready")
    body = r.json()
    assert "retrieval_degraded" in body
    assert isinstance(body["retrieval_degraded"], bool)
    assert isinstance(body["retrieval_reasons"], dict)
    # 与「索引不完整」是两件不同的降级，必须分开表达
    assert "degraded" in body
    if body["retrieval_degraded"]:
        assert body["retrieval_reasons"]  # 降级必须带原因，否则排障又回到猜


def test_health_exposes_vector_active(anon_client):
    """liveness 不拦依赖，但「向量有没有在走」必须看得见。"""
    r = anon_client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert "vector_active" in body
    assert body["ok"] is True
