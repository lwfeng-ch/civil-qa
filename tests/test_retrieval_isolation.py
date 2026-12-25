"""Request-local retrieval evidence, with offline scores and a controlled schedule."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from app.config import Config
from app.corpus.parser import Article
from app.retrieval import hybrid
from app.retrieval.hybrid import Retriever
from app.retrieval.rerank import NvidiaReranker, OnnxReranker


OK = "租赁合同如何解除"
FLAT = "借款合同如何解除"


def make_retriever(tmp_path):
    cfg = Config()
    cfg.corpus.index_dir = str(tmp_path)
    cfg.retrieval.vector_enabled = cfg.retrieval.rerank_enabled = False
    cfg.retrieval.rerank_candidates = cfg.retrieval.top_k = 3
    cfg.retrieval.rerank_min_spread = 0.5
    articles = [Article("民法典", "民法典", i, str(i), text) for i, text in enumerate(
        ["租赁合同约定租金", "借款合同约定利息", "技术合同"], 1
    )]
    r = Retriever(cfg, articles)
    r.vector = SimpleNamespace(search=lambda query, top_k: [(a.id, 1.0) for a in articles])
    r.reranker = OnnxReranker(SimpleNamespace(score=lambda q, texts: [1., 1., 1.] if q == FLAT else [1., 4., 0.]), cfg)
    return r


def interleave(first, second, target, method, run):
    returned, release = Event(), Event()
    original = getattr(target, method)

    def pause(query, *args, **kwargs):
        result = original(query, *args, **kwargs)
        if query == first:
            returned.set()
            assert release.wait(10)
        return result

    setattr(target, method, pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        waiting = pool.submit(run, first)
        try:
            assert returned.wait(10)
            completed = pool.submit(run, second).result(timeout=10)
        finally:
            release.set()
        return {first: waiting.result(timeout=10), second: completed}


@pytest.mark.parametrize("first, second", [(OK, FLAT), (FLAT, OK)])
@pytest.mark.parametrize("shared", [True, False])
def test_rerank_interleaving_matches_serial(tmp_path, first, second, shared):
    r = make_retriever(tmp_path)
    other = r if shared else make_retriever(tmp_path)

    def run(query):
        current = r if query == first else other
        hits, record = current.search_with_record(query)
        return [(h.article.id, h.score, h.source, h.features) for h in hits], record

    expected = {q: run(q) for q in (OK, FLAT)}
    assert expected[OK][1]["rerank_active"] is True and expected[OK][1]["rerank_reason"] is None
    assert expected[FLAT][1]["rerank_active"] is False and expected[FLAT][1]["rerank_reason"] == "low_spread"
    assert expected[FLAT][1]["rerank_attempted"] is expected[FLAT][1]["degraded"] is True
    assert interleave(first, second, r.reranker, "rerank_with_meta", run) == expected
    assert r.search(OK) == r.search_with_record(OK)[0]


def test_recall_and_candidate_boundaries(tmp_path):
    r = make_retriever(tmp_path)
    r.cfg.retrieval.rerank_candidates = 4
    hits, skipped = r.search_with_record("民法典第1条", top_k=1)
    assert skipped["recall_layers"] == ["bm25", "vector", "article_no"]
    assert hits[0].source == "article_no" and hits[0].score == r.cfg.retrieval.article_boost
    assert skipped["rerank_reason"] == "too_few_candidates"
    assert skipped["rerank_active"] is skipped["rerank_attempted"] is skipped["degraded"] is False
    r.vector.search = lambda query, top_k: []
    empty, record = r.search_with_record("")
    assert not empty and record["recall_layers"] == ["bm25", "vector"]
    assert record["vector_active"] is True and record["rerank_reason"] == "too_few_candidates"


def test_no_scores_and_legacy_ranker_have_no_success_evidence(tmp_path):
    r = make_retriever(tmp_path)
    r.reranker = NvidiaReranker(SimpleNamespace(rerank=lambda q, passages: []), r.cfg)
    hits, skipped = r.search_with_record(OK)
    assert skipped["rerank_reason"] == "no_scores" and skipped["rerank_active"] is False
    assert skipped["rerank_attempted"] is True and skipped["degraded"] is None
    r.reranker.rerank = lambda q, candidates, k: candidates[::-1]
    r.reranker.last_meta = {"rerank_skipped": "low_spread"}
    reversed_hits, legacy = r.search_with_record(OK)
    assert [h.article.id for h in reversed_hits] == [h.article.id for h in reversed(hits)]
    assert legacy["rerank_reason"] == "unknown" and legacy["degraded"] is None


@pytest.mark.parametrize("layer, failure", [("vector", "search_failed"), ("rerank", "failed")])
def test_shared_cooldown_and_recovery_keep_prior_record(tmp_path, monkeypatch, layer, failure):
    r = make_retriever(tmp_path)
    clock = SimpleNamespace(time=lambda: 100., strftime=hybrid.time.strftime)
    monkeypatch.setattr(hybrid, "time", clock)
    target, method = (r.vector, "search") if layer == "vector" else (r.reranker.model, "score")
    working = getattr(target, method)

    def fail(*args, **kwargs):
        raise ValueError("PRIVATE")

    setattr(target, method, fail)
    _, failed = r.search_with_record(OK)
    setattr(target, method, working)
    _, cooled = r.search_with_record(OK)
    assert r.health["degraded"] and not cooled[f"{layer}_active"]
    clock.time = lambda: 100. + r.cooldown_s
    _, recovered = r.search_with_record(OK)
    assert recovered[f"{layer}_active"] and recovered[f"{layer}_reason"] is None
    assert not r.health["degraded"] and r.health[f"{layer}_last_error"]
    assert failed[f"{layer}_reason"] == failure and cooled[f"{layer}_reason"] == "cooldown"
    assert failed["degraded"] and cooled["degraded"] and "PRIVATE" not in repr(failed)


def test_expired_request_skips_layers_without_starting_cooldown(tmp_path, monkeypatch):
    r = make_retriever(tmp_path)
    monkeypatch.setattr(hybrid.consultation, "expired", lambda: True)
    _, expired = r.search_with_record("合同")
    assert expired["recall_layers"] == ["bm25"] and not expired["rerank_attempted"]
    assert expired["vector_reason"] == expired["rerank_reason"] == "deadline_exceeded"
    assert expired["degraded"] is None
    monkeypatch.setattr(hybrid.consultation, "expired", lambda: False)
    _, current = r.search_with_record(OK)
    assert current["rerank_active"] and current["vector_active"] and not current["degraded"]


def run_mode(tmp_path, mode, r, queries):
    from app.loop.driver import FakeDriver
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline

    driver = FakeDriver()
    if mode == "loop":
        driver._queries = lambda q: queries
        runner = Engine(r.cfg, retriever=r, driver=driver)
    else:
        runner = FixedPipeline(r.cfg, retriever=r, driver=driver)
        runner._expand_queries = lambda q, intent: queries
    events = []
    result = runner.run(queries[0], trace_dir=tmp_path, trace_source="test", on_event=events.append)
    searches = [e for e in events if e["event"] == "search"]
    assert [e["query"] for e in searches] == queries
    return searches, (result.status, result.answer, [c.article_id for c in result.citations], result.evidence_ids)


@pytest.mark.parametrize("mode", ["loop", "pipeline"])
def test_each_subquery_keeps_its_record_and_original_hits(tmp_path, mode):
    r = make_retriever(tmp_path)
    queries = [OK, FLAT]
    events, answer = run_mode(tmp_path, mode, r, queries)
    for event, query in zip(events, queries):
        hits = r.search(query)
        record = event["retrieval"]
        assert record["rerank_attempted"] and record["vector_active"]
        assert record["rerank_reason"] == ("low_spread" if query == FLAT else None)
        assert record["degraded"] is (query == FLAT)
        if mode == "loop":
            assert event["hits"] == [h.article.id for h in hits]
            assert event["sources"] == [h.source for h in hits[:3]]
            assert event["top_scores"] == [round(h.score, 4) for h in hits[:3]]
        else:
            assert event["hits"] == len(hits)

    # An override of the legacy entry point must not be bypassed by the inherited API.
    calls = []
    original = r.search

    def legacy(query, *args, **kwargs):
        calls.append((query, args, kwargs))
        return original(query, *args, **kwargs)

    r.search = legacy
    old_events, old_answer = run_mode(tmp_path, mode, r, queries)
    assert [item[0] for item in calls] == queries
    assert [e["retrieval"] for e in old_events] == [{}, {}]
    assert answer == old_answer and answer[1] and answer[2] and answer[3]
    for _, args, kwargs in calls:
        if mode == "loop":
            assert args == (3,) and kwargs["question"] == OK and "use_domain_prior" in kwargs
        else:
            assert not args and set(kwargs) == {"top_k", "intent"}


def test_adapter_ignores_legacy_health_and_does_not_retry_exceptions():
    calls = []

    class Legacy:
        @property
        def health(self):
            raise AssertionError("service health read")

        def search(self, query, top_k):
            calls.append(query)
            return []

    r = Legacy()
    assert hybrid.search_recorded(r, OK, 1) == ([], {})

    def broken(query, top_k):
        raise TypeError("inside search")

    r.search_with_record = broken
    with pytest.raises(TypeError, match="inside search"):
        hybrid.search_recorded(r, FLAT, 1)
    assert calls == [OK]


@pytest.mark.parametrize("mode", ["loop", "pipeline"])
def test_event_does_not_copy_untrusted_fields_or_mutable_layers(tmp_path, mode):
    r = make_retriever(tmp_path)
    hits, record = r.search_with_record(OK)
    record.update(query="PRIVATE", token="PRIVATE", vector_last_error="PRIVATE", index_meta={"id": "PRIVATE"},
                  rerank_reason="failed: PRIVATE", rerank_active="PRIVATE")
    record["recall_layers"].append("PRIVATE")
    r.search_with_record = lambda *a, **kw: (hits, record)
    events, _ = run_mode(tmp_path, mode, r, [OK])
    record["recall_layers"].clear()
    snapshot = events[0]["retrieval"]
    assert "PRIVATE" not in repr(snapshot) and OK not in repr(snapshot)
    assert snapshot["recall_layers"] == ["bm25", "vector"]
    assert snapshot.get("rerank_active") is not True


@pytest.mark.parametrize("mode", ["loop", "pipeline"])
@pytest.mark.parametrize("enabled, reason, status", [
    (False, "disabled", "disabled"), (True, "missing_api_key", "degraded"),
])
def test_mode_event_and_evaluation_distinguish_missing_credentials(tmp_path, mode, enabled, reason, status):
    from app.eval_health import search_health

    r = make_retriever(tmp_path)
    r.cfg.retrieval.rerank_backend = "nvidia"
    r.cfg.retrieval.rerank_enabled = enabled
    r.reranker = r._init_reranker(r.cfg)
    events, _ = run_mode(tmp_path, mode, r, [OK])
    record = events[0]["retrieval"]
    assert not record["rerank_attempted"] and record["rerank_reason"] == reason
    assert search_health(record) == {
        "retrieval_status": status, "vector_status": "healthy", "rerank_status": reason,
    }


@pytest.mark.parametrize("mode", ["loop", "pipeline"])
@pytest.mark.parametrize("first, second", [(OK, FLAT), (FLAT, OK)])
@pytest.mark.parametrize("shared", [True, False])
def test_search_interleaving_matches_serial(tmp_path, mode, first, second, shared):
    r = make_retriever(tmp_path)
    other = r if shared else make_retriever(tmp_path)

    def run(query):
        current = r if query == first else other
        events, answer = run_mode(tmp_path, mode, current, [query])
        event = events[0]
        return event["retrieval"], event["hits"], event.get("top_scores"), event.get("sources"), answer

    expected = {q: run(q) for q in (OK, FLAT)}
    assert expected[OK][0]["rerank_reason"] is None and not expected[OK][0]["degraded"]
    assert expected[FLAT][0]["rerank_reason"] == "low_spread" and expected[FLAT][0]["degraded"]
    assert interleave(first, second, r, "search_with_record", run) == expected


@pytest.mark.parametrize("mode", ["loop", "pipeline"])
def test_capture_keeps_middle_failure_and_original_hits(tmp_path, mode):
    from app.eval_worker import Capture
    from app.loop.driver import FakeDriver
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline

    r = make_retriever(tmp_path)
    runner = (Engine if mode == "loop" else FixedPipeline)(r.cfg, retriever=r, driver=FakeDriver())
    queries = [FLAT, OK]
    if mode == "loop":
        runner.driver._queries = lambda q: queries
    else:
        runner._expand_queries = lambda q, intent: queries
    capture = Capture(lambda: runner)
    capture.run(FLAT, trace_dir=tmp_path, trace_source="test")
    turn = capture.turns[0]
    searches = [e["fields"] for e in turn["events"] if e["event"] == "search"]
    assert [e["rerank_status"] for e in searches] == ["low_spread", "healthy"]
    assert all(isinstance(e["hits"], list if mode == "loop" else int) for e in searches)
    assert turn["retrieval_status"] == "degraded"


def test_chapter_and_expansion_are_local_even_when_not_in_top_hits(tmp_path):
    from app.retrieval.hybrid import SearchHit

    r = make_retriever(tmp_path)
    r._chapter_sig = {}
    r._chapter_recall = SimpleNamespace(enabled=True, head=0, weight=0.0)
    r._chapter_recall_query = lambda intent, fused: ("PRIVATE", None)
    r._relations = object()

    def expand(hits, pool):
        hits.append(SearchHit(Article("民法典", "民法典", 4, "四", "扩展"), 0., "expand"))
        return 1

    r._inject_expansion = expand
    r.reranker = None
    hits, chapter = r.search_with_record(OK, top_k=1)
    r._chapter_recall_query = lambda intent, fused: (None, "skip")
    r._relations = None
    _, plain = r.search_with_record(OK, top_k=1)
    assert len(hits) == 1 and hits[0].source != "expand"
    assert chapter["recall_layers"] == ["bm25", "vector", "chapter", "expand"]
    assert "PRIVATE" not in repr(chapter) and plain["recall_layers"] == ["bm25", "vector"]


def test_mid_inference_timeout_keeps_unknown_without_poisoning_next_search(tmp_path, monkeypatch):
    from app.eval_health import search_health

    r = make_retriever(tmp_path)
    timed_out = Event()
    monkeypatch.setattr(hybrid.consultation, "expired", timed_out.is_set)
    original = r.reranker.model.score

    def expire(query, texts):
        timed_out.set()
        return original(query, texts)

    r.reranker.model.score = expire
    _, record = hybrid.search_recorded(r, OK)
    assert record["rerank_attempted"] and not record["rerank_active"]
    assert record["rerank_reason"] == "deadline_exceeded" and record["degraded"] is None
    assert search_health(record)["retrieval_status"] == "unknown"
    timed_out.clear()
    r.reranker.model.score = original
    _, recovered = hybrid.search_recorded(r, OK)
    assert recovered["rerank_active"] and recovered["degraded"] is False
