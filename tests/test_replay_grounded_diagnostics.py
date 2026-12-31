"""Synthetic checks for the offline archive reader. No private fixtures required."""

import json

import pytest

from scripts import replay_grounded_diagnostics as replay


def stream(*events):
    return b"\n".join(json.dumps(dict(session="a", seq=i, source="eval", event=e)).encode()
                       for i, e in enumerate(events, 1))


@pytest.mark.parametrize("events", [("decision", "final"), ("start", "start"), ("start", "final", "verify")])
def test_reject_broken_boundaries(events):
    with pytest.raises(ValueError):
        list(replay.sessions(stream(*events)))


@pytest.mark.parametrize("field,new", [("seq", 3), ("session", "b"), ("source", "web")])
def test_reject_bad_session_metadata(field, new):
    rows = list(map(json.loads, stream("start", "final").splitlines()))
    rows[1][field] = new
    with pytest.raises(ValueError):
        list(replay.sessions(b"\n".join(json.dumps(row).encode() for row in rows)))


def test_incomplete_session_is_distinguished():
    (events, complete), = replay.sessions(stream("start", "decision", "verify"))
    assert not complete and events[-1]["seq"] == 3


def test_retry_count_distinguishes_final_and_another_call(monkeypatch):
    for key in ("FAIR", "FOCUSED", "GROUNDED"):
        monkeypatch.setenv("CIVIL_QA_" + key, "1")
    decision = dict(event="decision", tool="submit_answer", valid=True, args={"basis": ["《示例法》第1条"]})
    verify = dict(event="verify", status="retry", step="empty", checks=["empty_answer"], attempt=1)
    events = [decision, verify, decision, dict(verify, attempt=2), {"event": "final"}]
    rows = list(replay.retry_events(events))
    assert [r["continued"] for r in rows] == [True, False]
    assert all(r["target"] for r in rows)
    assert rows[0]["changed"] and rows[0]["explicit"]
    assert not rows[1]["changed"]
    assert "《示例法》" not in json.dumps(rows, ensure_ascii=False)


def test_reject_unlinked_verify():
    with pytest.raises(ValueError):
        list(replay.retry_events([dict(event="verify", status="retry", attempt=1), {"event": "final"}]))


def test_checked_input_fails_on_drift(tmp_path):
    file = tmp_path / "archive"
    file.write_bytes(b"modified")
    with pytest.raises(ValueError):
        replay.checked(file, "0" * 64)


@pytest.mark.parametrize("change", [{"status": "give_up"}, {"cited": ["other"]}, {"actions": []},
                                     {"verifications": [{"checks": ["different"]}]}])
def test_turn_checks_match_archive(change):
    events = [dict(event="decision", tool="submit_answer"), dict(event="verify", checks=["refs:1"]),
              dict(event="final", status="pass", citations=["ref"])]
    turn = dict(status="passed", cited=["ref"], actions=["submit_answer"], verifications=[{"checks": ["refs:1"]}])
    replay.validate_turn(events, turn)
    with pytest.raises(ValueError):
        replay.validate_turn(events, dict(turn, **change))


def test_transport_failure_is_not_a_submission(monkeypatch):
    for key in ("FAIR", "FOCUSED", "GROUNDED"):
        monkeypatch.setenv("CIVIL_QA_" + key, "1")
    events = [
        dict(event="decision", tool="submit_answer", valid=True, args={"answer": "原稿"}),
        dict(event="verify", status="retry", checks=["refs:0", "no_citation"], attempt=1),
        dict(event="retry"), dict(event="decision", valid=False), dict(event="decision_transport_error"),
        dict(event="final"),
    ]
    row, = replay.retry_events(events)
    assert row["continued"] and row["next_outcome"] == "transport_error"
    assert not row["changed"] and not row["target"]
