"""健康检查分层：liveness 恒真，readiness 只拦不可降级的依赖。

这两件事混在一个端点里，是「健康检查自己制造故障」的常见成因：
把向量检索的冷却窗算进健康判定，负载均衡就会把还能正常回答的实例踢下线。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api import public, runtime
from app.corpus import parser
from app.corpus.db import build_db


def _article(law, number, statute=""):
    return parser.Article(law, law, number, "", "测试条文", statute=statute)


@pytest.fixture
def snapshot(monkeypatch, tmp_path):
    """数据库、索引存在性与运行中条文相互独立，绝不构造真实检索器。"""
    cfg = runtime.cfg()
    monkeypatch.setattr(cfg.corpus, "index_dir", str(tmp_path))
    monkeypatch.setattr(cfg.corpus, "law_abbr", "甲")
    monkeypatch.setattr(cfg.corpus, "expected_total", 2)
    monkeypatch.setattr(parser, "STATUTE_SOURCES", (parser.LawSource("", "乙", "乙", expected_total=1),))
    rows = [_article("甲", 1), _article("甲", 2), _article("乙", 1)]
    build_db(rows, cfg.db_path)
    cfg.index_path.touch()
    instance = SimpleNamespace(articles=rows, health={"vector_active": False, "degraded": False})
    monkeypatch.setitem(runtime._state, "retriever", instance)
    monkeypatch.setattr(runtime, "Retriever", lambda *_: pytest.fail("不应启动检索器"))
    return instance


@pytest.mark.parametrize("case", ["complete", "main_only", "missing_one", "duplicate_fill"])
def test_registered_coverage(anon_client, monkeypatch, tmp_path, case):
    cfg = runtime.cfg()
    monkeypatch.setattr(cfg.corpus, "index_dir", str(tmp_path))
    cfg.index_path.touch()
    cfg.db_path.touch()
    main = cfg.corpus
    sources = (main, *parser.STATUTE_SOURCES)
    rows = [_article(s.law_abbr, n) for s in sources for n in range(1, s.expected_total + 1)]
    total = len(rows)
    complete, covered = len(sources), total
    if case == "main_only":
        rows = rows[:main.expected_total]
        complete, covered = 1, main.expected_total
    elif case == "missing_one":
        rows.pop()
        complete, covered = complete - 1, total - 1
    elif case == "duplicate_fill":
        size = sources[-1].expected_total
        rows[-size:] = [rows[0]] * size
        complete, covered = complete - 1, total - size
    monkeypatch.setitem(runtime._state, "retriever", SimpleNamespace(articles=rows, health={}))
    response = anon_client.get("/api/ready")
    body = response.json()
    assert response.status_code == 200 and body["ok"] is True
    assert body["articles"] == len(rows) and body["expected_total"] == main.expected_total
    assert body["checks"]["articles_complete"] is True
    assert body["degraded"] is (case != "complete")
    assert body["corpus_coverage"] == {
        "status": "complete" if case == "complete" else "incomplete",
        "complete_laws": complete, "expected_laws": len(sources),
        "covered_articles": covered, "expected_articles": total,
    }


def test_coverage_only_counts_unambiguous_registered_numbers(snapshot):
    rows = [SimpleNamespace(law_abbr=" 《甲》 ", article_no=2), _article("乙", 1, "《乙》"),
            _article("甲", 1, "乙"), _article("丙", 1), _article("甲", 2)]
    rows.extend(_article("甲", n) for n in (0, -1, 3, True, "1", 1.0, None))
    result = runtime.corpus_coverage(runtime.cfg().corpus, rows)
    assert result == {
        "status": "incomplete", "complete_laws": 1, "expected_laws": 2,
        "covered_articles": 2, "expected_articles": 3,
        "gaps": [{"law_abbr": "甲", "expected": 2, "covered": 1, "missing": 1}],
    }
    rows.append(_article("", 1, "甲"))
    assert runtime.corpus_coverage(runtime.cfg().corpus, rows)["status"] == "complete"


@pytest.mark.parametrize("abbr,total", [(" 《甲》 ", 1), (" ", 1), ("乙", 0), ("乙", -1),
                                         ("乙", None), ("乙", True), ("乙", "1")])
def test_coverage_unknown_for_unreliable_registration(snapshot, monkeypatch, abbr, total):
    monkeypatch.setattr(parser, "STATUTE_SOURCES", (parser.LawSource("", "乙", abbr, expected_total=total),))
    assert runtime.corpus_coverage(runtime.cfg().corpus, snapshot.articles) == {"status": "unknown"}


def test_coverage_tracks_registration_and_loaded_instance(snapshot, monkeypatch):
    corpus = runtime.cfg().corpus
    assert runtime.loaded_retriever() is snapshot
    monkeypatch.setattr(corpus, "expected_total", 10**12)
    result = runtime.corpus_coverage(corpus, snapshot.articles)
    assert result["expected_articles"] == 10**12 + 1
    assert result["gaps"] == [{"law_abbr": "甲", "expected": 10**12, "covered": 2, "missing": 10**12 - 2}]
    monkeypatch.setattr(parser, "STATUTE_SOURCES", ())
    assert runtime.corpus_coverage(corpus, snapshot.articles)["expected_laws"] == 1
    runtime.reset_retriever()
    assert runtime.loaded_retriever() is None


@pytest.mark.parametrize("failure", ["index", "db", "load", "empty", "articles"])
def test_base_failures_keep_liveness(anon_client, snapshot, monkeypatch, failure):
    cfg = runtime.cfg()
    if failure == "index":
        cfg.index_path.unlink()
    if failure == "db":
        cfg.db_path.unlink()
    if failure == "empty":
        snapshot.articles = []
    if failure == "articles":
        del snapshot.articles
    calls = []

    def load():
        calls.append(1)
        if failure == "load":
            raise OSError("索引读取失败")
        return snapshot

    monkeypatch.setattr(public, "retriever", load)
    ready = anon_client.get("/api/ready")
    body = ready.json()
    assert ready.status_code == 503 and body["ok"] is False and body["degraded"] is False
    health = anon_client.get("/api/health")
    assert health.status_code == 200 and health.json()["ok"] is True
    assert health.json()["articles"] == body["articles"] == (3 if failure == "db" else 0)
    assert len(calls) == (0 if failure == "index" else 2)
    if failure != "db":
        assert body["corpus_coverage"] == {"status": "unknown"}
    if failure == "load":
        assert health.json()["vector_active"] is None


@pytest.mark.parametrize("layer", ["disabled", "vector", "rerank", "snapshot"])
@pytest.mark.parametrize("gap", [False, True])
def test_retrieval_diagnostics_are_independent(anon_client, snapshot, layer, gap):
    if gap:
        snapshot.articles.pop()
    down = layer in ("vector", "rerank")
    if layer == "snapshot":
        del snapshot.health
    else:
        snapshot.health.update(degraded=down, vector_reason="disabled", rerank_reason="disabled",
                               vector_last_error="historical")
        if down:
            snapshot.health[f"{layer}_reason"] = "cooldown"
    response = anon_client.get("/api/ready")
    body = response.json()
    assert response.status_code == 200 and body["degraded"] is gap
    assert body["retrieval_degraded"] is down and "proxy_env_problems" in body["network"]
    if layer == "snapshot":
        assert body["retrieval"] == body["retrieval_reasons"] == {}
        live = anon_client.get("/api/health").json()
        assert live["vector_active"] is None and live["articles"] == len(snapshot.articles)
    else:
        assert body["retrieval_reasons"]["vector_last_error"] == "historical"
        if down:
            assert body["retrieval_reasons"][f"{layer}_reason"] == "cooldown"


def test_stats_and_ready_follow_current_snapshot(admin_client, anon_client, snapshot, monkeypatch):
    def check(gaps):
        public_body = anon_client.get("/api/ready").json()
        stats = admin_client.get("/api/stats").json()
        assert stats["total"] == 3 and "index" in stats and "provider" in stats
        assert "gaps" not in public_body["corpus_coverage"]
        assert stats["corpus_coverage"] == {**public_body["corpus_coverage"], "gaps": gaps}

    check([])
    snapshot.articles = [snapshot.articles[0]] * 3
    check([{"law_abbr": "甲", "expected": 2, "covered": 1, "missing": 1},
           {"law_abbr": "乙", "expected": 1, "covered": 0, "missing": 1}])
    runtime.reset_retriever()
    assert admin_client.get("/api/stats").json()["corpus_coverage"] == {"status": "unknown"}
    monkeypatch.setitem(runtime._state, "retriever", SimpleNamespace(articles=[_article("乙", 1)], health={}))
    check([{"law_abbr": "甲", "expected": 2, "covered": 0, "missing": 2}])


@pytest.mark.parametrize("case", ["cold", "missing_index", "empty", "bad_rows", "bad_registration"])
def test_stats_unknown_keeps_other_fields(admin_client, anon_client, snapshot, monkeypatch, case):
    class BrokenRows(list):
        def __iter__(self):
            raise ValueError("内部异常")

    if case == "cold":
        runtime.reset_retriever()
    elif case == "missing_index":
        runtime.cfg().index_path.unlink()
    elif case == "empty":
        snapshot.articles.clear()
    elif case == "bad_rows":
        snapshot.articles = BrokenRows(snapshot.articles)
    else:
        monkeypatch.setattr(runtime.cfg().corpus, "expected_total", None)
    stats = admin_client.get("/api/stats").json()
    assert stats["total"] == 3 and "index" in stats and "provider" in stats
    assert stats["corpus_coverage"] == {"status": "unknown"}
    if case in ("bad_rows", "bad_registration"):
        response = anon_client.get("/api/ready")
        body = response.json()
        assert response.status_code == 200 and body["ok"] is True and body["degraded"] is True
        assert body["corpus_coverage"] == stats["corpus_coverage"] and body["articles"] == 3


def test_stats_preserves_missing_database_error(admin_client, snapshot):
    runtime.cfg().db_path.unlink()
    assert admin_client.get("/api/stats").status_code == 404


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
