"""Verify multi-query evidence selection and the opt-in boundary."""
from types import SimpleNamespace

from app.config import load_config
from app.loop.engine import Engine, _balanced_search, _merge_query_ranks
from app.loop.driver import FakeDriver
from app.retrieval.hybrid import Retriever


def _row(key, rank, score=1.0):
    return {"id": key, "query_rank": rank, "evidence": SimpleNamespace(score=score)}


def test_merge_reserves_each_query_head_and_keeps_best_evidence():
    a = [_row(k, i) for i, k in enumerate("abcdx", 1)]
    b = [_row(k, i, 0.1) for i, k in enumerate("uved", 1)]
    rows = _merge_query_ranks(a + b)
    assert [r["id"] for r in rows] == list("aubvdcex")
    assert rows[4] is a[3]
    assert _merge_query_ranks([]) == []


def test_balanced_search_opt_in(monkeypatch):
    monkeypatch.delenv("CIVIL_QA_BALANCED_SEARCH", raising=False)
    assert not _balanced_search()
    monkeypatch.setenv("CIVIL_QA_BALANCED_SEARCH", "1")
    assert _balanced_search()


def test_balanced_initial_plan_keeps_user_question(monkeypatch, tmp_path, index_ready):
    monkeypatch.setenv("CIVIL_QA_BALANCED_SEARCH", "1")
    cfg = load_config()
    cfg.loop.max_plan_queries = 2
    engine = Engine(cfg, retriever=Retriever(cfg), driver=FakeDriver(mode="normal"))
    events = []
    question = "民法典第733条规定房屋租赁合同期满，出租人可以收回房屋吗？"
    engine.run(question, trace_dir=tmp_path, trace_source="test", on_event=events.append)
    searches = [e["query"] for e in events if e["event"] == "search"]
    assert searches[0] == question
    assert len(searches) <= 2
    assert len(searches) == len(set(searches))
