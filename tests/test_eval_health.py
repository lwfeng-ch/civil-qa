"""Offline retrieval evidence for the private evaluation workbench."""

import json
import threading
from types import SimpleNamespace

import pytest

from tests.test_eval_jobs import answer


HEALTHY = dict(vector_active=True, vector_reason=None, rerank_active=True, rerank_reason=None, degraded=False)
FAILED = dict(HEALTHY, vector_active=False, vector_reason="search_failed: PRIVATE", degraded=True)
DISABLED = dict(HEALTHY, rerank_active=False, rerank_reason="disabled")


def capture_turn(*snapshots, end="final"):
    from app.eval_worker import Capture

    def run(question, on_event):
        for snapshot in snapshots:
            on_event(dict(event="search", retrieval=snapshot))
        if end:
            on_event(dict(event=end))
        result = answer(question, on_event=lambda _: None)
        if end == "blocked":
            result.status = "blocked"
        return result

    capture = Capture(lambda: SimpleNamespace(run=run))
    capture.run("question")
    return capture.turns[0]


@pytest.mark.parametrize(
    "snapshot, expected",
    [
        (HEALTHY, "healthy"),
        (DISABLED, "disabled"),
        (dict(HEALTHY, vector_active=False, vector_reason="disabled"), "disabled"),
        (dict(HEALTHY, rerank_reason="too_few_candidates"), "healthy"),
        (dict(HEALTHY, rerank_reason="low_spread", degraded=True), "degraded"),
        (dict(HEALTHY, vector_last_error="PRIVATE"), "healthy"),
        ({"degraded": True}, "degraded"),
        ({"degraded": False}, "unknown"),
        (dict(vector_active=True, rerank_active=True, degraded=False), 'unknown'),
        (dict(HEALTHY, degraded=0), "unknown"),
        (dict(HEALTHY, vector_active="false"), "unknown"),
        (dict(HEALTHY, rerank_active=False), "unknown"),
        (dict(HEALTHY, rerank_reason={"message": "PRIVATE"}), "unknown"),
        (["PRIVATE"], "unknown"),
        (None, "unknown"),
    ],
)
def test_search_requires_valid_current_evidence(snapshot, expected):
    turn = capture_turn(snapshot)
    assert turn.get("retrieval_status") == expected
    fields = turn["events"][0]["fields"]
    assert fields["retrieval_status"] == expected
    assert set(fields) == {"retrieval_status", "vector_status", "rerank_status"}
    assert all(isinstance(v, str) for v in fields.values())
    assert "PRIVATE" not in json.dumps(turn)


@pytest.mark.parametrize("active", [True, False, 0, 1, None, "false"])
def test_too_few_candidates_requires_boolean_evidence(active):
    turn = capture_turn(dict(HEALTHY, rerank_reason="too_few_candidates", rerank_active=active))
    fields = turn["events"][0]["fields"]
    assert fields["rerank_status"] == ("too_few_candidates" if isinstance(active, bool) else "unknown")
    assert turn["retrieval_status"] == ("healthy" if isinstance(active, bool) else "unknown")


@pytest.mark.parametrize("reason, projected, status", [
    ("disabled", "disabled", "disabled"),
    ("missing_api_key", "missing_api_key", "degraded"),
    ("deadline_exceeded", "unknown", "unknown"),
    ("no_scores", "unknown", "unknown"),
])
def test_current_skip_reason_projection(reason, projected, status):
    turn = capture_turn(dict(HEALTHY, rerank_active=False, rerank_reason=reason))
    assert turn["events"][0]["fields"]["rerank_status"] == projected
    assert turn["retrieval_status"] == status


def test_projection_retains_mid_turn_failure_without_exposing_payloads():
    snapshot = dict(FAILED, index_meta={"nested": "PRIVATE"}, rerank_last_error="PRIVATE")
    turn = capture_turn(HEALTHY, snapshot, dict(HEALTHY, vector_last_error="PRIVATE"))
    assert turn.get("retrieval_status") == "degraded"
    searches = [event["fields"] for event in turn["events"] if event["event"] == "search"]
    assert [fields["retrieval_status"] for fields in searches] == ["healthy", "degraded", "healthy"]
    assert searches[1]["vector_status"] == "search_failed"
    assert "PRIVATE" not in json.dumps(turn)
    assert capture_turn(None, HEALTHY)["retrieval_status"] == "unknown"
    assert capture_turn(FAILED, None)["retrieval_status"] == "degraded"


def test_no_search_needs_evidence_of_a_completed_turn():
    assert capture_turn().get("retrieval_status") == "no_search"
    assert capture_turn(end="blocked")["retrieval_status"] == "no_search"
    assert capture_turn(end=None)["retrieval_status"] == "unknown"
    assert capture_turn(HEALTHY, end=None)["retrieval_status"] == "unknown"
    assert capture_turn(FAILED, end=None)["retrieval_status"] == "degraded"


def test_health_counts_have_fixed_keys_and_include_legacy_rows():
    from app.eval_health import summarize_health

    rows = [{"retrieval_health": s} for s in ("healthy", "no_search", "degraded", "disabled", "unknown")]
    rows.extend([{}, {"retrieval_health": "PRIVATE"}, {"retrieval_health": ["PRIVATE"]}])
    assert summarize_health(rows) == dict(healthy=1, disabled=1, degraded=1, unknown=4, no_search=1)
    assert summarize_health([]) == dict(healthy=0, disabled=0, degraded=0, unknown=0, no_search=0)


def test_resume_preserves_earlier_turns_and_does_not_share_faults_between_questions(tmp_path, monkeypatch):
    from app import eval_worker
    from app.eval_report import detail

    entered, release = threading.Event(), threading.Event()

    def run(question, on_event, **kwargs):
        if question == "first":
            entered.set()
            assert release.wait(8)
            on_event(dict(event="search", retrieval=FAILED))
        if question == "error":
            raise RuntimeError("PRIVATE")
        on_event(dict(event="search", retrieval=dict(HEALTHY, vector_last_error="PRIVATE")))
        on_event(dict(event="final"))
        return answer(question, on_event=lambda _: None)

    monkeypatch.setenv("CIVIL_QA_EVAL_DB", str(tmp_path / "eval.db"))
    monkeypatch.setattr(eval_worker, "Retriever", lambda cfg: object())
    monkeypatch.setattr(eval_worker, "Engine", lambda *a, **kw: SimpleNamespace(run=run))
    service = eval_worker.Workbench()
    try:
        items = [
            dict(id="a", question="first", turns=["first", "recovered"]),
            dict(id="b", question="next"),
            dict(id="c", question="error", turns=["error", "skipped"]),
        ]
        source = service.store.create_set(1, "test.jsonl", items)
        batch, _ = service.start(1, source["id"], source["version"], "normal", "request")
        rid = batch["id"]
        assert entered.wait(4)
        service.stop(1, rid, 1)
        release.set()
        service.thread.join(5)
        before = service.store.snapshot(1, rid)
        assert before["run"]["done"] == 1
        assert before["rows"][0].get("retrieval_health") == "degraded"
        service.resume(1, rid, 1)
        service.thread.join(5)
        after = service.store.snapshot(1, rid)
        assert after["run"]["status"] == "completed"
        assert [r["retrieval_health"] for r in after["rows"]] == ["degraded", "healthy", "unknown"]
        assert after["rows"][:1] == before["rows"]
        first = detail(service.store, 1, rid, 1)
        initial = dict(healthy=0, disabled=0, degraded=1, unknown=0, no_search=0)
        assert before["summary"]["retrieval_health_counts"] == first["prefix"]["retrieval_health_counts"] == initial
        assert after["summary"]["retrieval_health_counts"] == dict(initial, healthy=1, unknown=1)
        assert [t["retrieval_status"] for t in first["turns"]] == ["degraded", "healthy"]
        last = detail(service.store, 1, rid, 3)
        assert [t["retrieval_status"] for t in last["turns"]] == ["unknown", "unknown"]
        assert "PRIVATE" not in json.dumps([first, last, after])
    finally:
        release.set()
        service.shutdown()


def test_trends_check_both_runs_without_hiding_history_or_exposing_config(tmp_path):
    from app.eval_store import Store, encode

    counts = dict(healthy=1, disabled=0, degraded=0, unknown=0, no_search=0)
    base = dict(n=1, overall_ok_rate=1.0, n_ok_rate_denominator=1, attribution_version="v2", retrieval_health_counts=counts)
    runs = [
        ("current", "m", "PRIVATE", base),
        ("same", "m", "PRIVATE", base),
        ("model", "other", "PRIVATE", base),
        ("profile", "m", "PRIVATE-2", base),
        ("legacy", "m", "PRIVATE", {}),
        ("mixed", "m", "PRIVATE", dict(base, attribution_version="mixed")),
        ("empty", "m", "PRIVATE", dict(base, n_ok_rate_denominator=0, overall_ok_rate=None)),
        ("partial", "m", "PRIVATE", dict(base, retrieval_health_counts={"healthy": 1})),
    ]
    for status in ("disabled", "degraded", "unknown", "no_search"):
        summary = dict(base, retrieval_health_counts={**counts, "healthy": 0, status: 1})
        runs.append((status, "m", "PRIVATE", summary))
    disabled = next(s for name, _, _, s in runs if name == 'disabled')
    disabled['disabled_layers'] = ['vector']
    runs.append(('different-layer', 'm', 'PRIVATE', dict(disabled, disabled_layers=['rerank'])))
    store = Store(tmp_path / "eval.db")
    try:
        with store.db(write=True) as db:
            for order, (rid, model, profile, summary) in enumerate(runs):
                db.execute(
                    """INSERT INTO eval_runs (id,creator_id,version,mode,driver,request_id,set_id,set_name,
                       items_json,model,profile_hash,must_not_kind,status,total,done,started_at,updated_at,
                       finished_at,summary_json) VALUES(?,1,'v','auto','real',?,'builtin','x','[]',?,?,
                       'text','completed',1,1,0,0,?,?)""",
                    (rid, rid, model, profile, order, encode(summary)),
                )
            for rid, row in [("current", dict(retrieval_health="healthy", stripped_count=2)), ("legacy", {})]:
                db.execute("INSERT INTO eval_rows VALUES(?,1,'q',?,'{}','[]')", (rid, encode(row)))
        current = store.snapshot(1, "current")
        assert [t["id"] for t in current["trend"]] == [r[0] for r in runs]
        assert [t["id"] for t in current["trend"] if t.get("comparable")] == ["current", "same"]
        assert all(t["comparison_note"] for t in current["trend"] if not t["comparable"])
        assert "PRIVATE" not in json.dumps(current)
        assert current["rows"][0]["stripped_count"] == 2
        assert current["rows"][0]["retrieval_health"] == "healthy"
        assert store.snapshot(1, "current", after=1)["rows"] == []
        legacy = store.snapshot(1, "legacy")
        assert legacy["rows"][0].get("retrieval_health") is None
        assert legacy["rows"][0].get("stripped_count") is None
        assert not any(t["comparable"] for t in legacy["trend"])
        assert not any(t["comparable"] for t in store.snapshot(1, "degraded")["trend"])
        assert [t["id"] for t in store.snapshot(1, "disabled")["trend"] if t["comparable"]] == ["disabled"]
    finally:
        store.close()
