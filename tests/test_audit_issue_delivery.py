from copy import deepcopy
from hashlib import sha256
import sqlite3

import pytest

from scripts.audit_issue_delivery import assess, checked, compare, observations, totals, turn_evidence


def fixture(ids, status="passed"):
    citations = ids if status == "passed" else []
    detail = dict(status=status, citations=citations, question="问题")
    turn = dict(status=status, cited=citations, searches=1, verifications=[])
    events = [dict(event="start", question="问题", session="s"), dict(event="search", hits=ids),
              dict(event="observation", kept=ids),
              dict(event="final", status="pass" if status == "passed" else status, citations=citations)]
    obs = dict(session_id="s", status=status, citations=len(citations), calls=[])
    return detail, turn, events, obs


@pytest.mark.parametrize("status", ["give_up", "blocked", "degraded"])
def test_nonpass_never_counts_draft_as_delivery(status):
    detail, turn, events, obs = fixture(["B"], status)
    if status == "blocked":
        events = [events[0], dict(event="blocked")]
        turn["searches"] = 0
    else:
        if status == "degraded":
            del events[-1]["citations"]
        review = dict(step="issue_gap", status="retry", attempt=1, checks=[], citations=["B"])
        turn["verifications"].append(review)
        events.insert(-1, dict(event="verify", **review))
    saved = turn_evidence(detail, turn, events, obs)
    assert saved["cited"] == set()
    assert saved["status"] == status
    assert saved["retries"] == ({} if status == "blocked" else {"issue_gap": 1})


def test_cross_turn_and_cross_observation_leakage_is_rejected():
    detail, turn, events, obs = fixture(["A"])
    events[1]["hits"] = []
    events[2]["kept"] = []
    with pytest.raises(ValueError, match="当问"):
        turn_evidence(detail, turn, events, obs)
    events[1]["hits"] = ["A"]
    events.insert(-1, dict(event="observation", kept=["A"]))
    with pytest.raises(ValueError, match="当块"):
        turn_evidence(detail, turn, events, obs)


def test_repeated_question_must_match_observed_session():
    detail, turn, events, obs = fixture(["A"])
    with pytest.raises(ValueError, match="观测"):
        turn_evidence(detail, turn, events, dict(obs, session_id="earlier"))
    with pytest.raises(ValueError, match="终态"):
        turn_evidence(detail, turn, events[:-1] + [dict(event="final", status="give_up")], obs)


def test_mixed_delivery_and_missing_categories_do_not_overlap():
    first, second = fixture(["A"]), fixture(["B"], "give_up")
    second[2][1]["hits"] = ["B", "C"]
    details, turns, events, observations = list(zip(first, second, strict=True))
    row = dict(gold=list("ABCD"), turn_details=details, status="give_up", all_turns_passed=False, citations=["A"])
    record = dict(row=row, turns=turns, calls=[])
    v = assess(record, iter(events), iter(observations))
    assert v["missing"] == {"not_retrieved": ["D"], "not_kept": ["C"], "kept_unused": ["B"]}
    assert v["turns"][0]["hits"]["cited"] == ["A"] and not v["turns"][1]["hits"]["cited"]
    assert not v["primary"] and not v["passed"]
    assert totals([v])["references"] == {"retrieved": 3, "kept": 2, "cited": 1}
    alt = deepcopy(v)
    alt["hits"]["cited"] = ["B", "C"]
    assert compare(v, alt) == dict(gained=["B", "C"], lost=["A"], delta_hits=1, delta_primary=0)
    with pytest.raises(ValueError, match="调用"):
        assess(dict(record, calls=[{}]), iter(events), iter(observations))
    with pytest.raises(ValueError, match="缺少逐问观测"):
        assess(record, iter(events), iter(observations[:1]))


def test_obs_pairs_attempts_to_their_own_trace_even_if_spans_interleave(tmp_path):
    path = tmp_path / "OBS.db"
    db = sqlite3.connect(path)
    try:
        db.executescript("""
            CREATE TABLE obs_traces (id,session_id,status,citations);
            CREATE TABLE obs_spans (trace_id,type,model,status_code,input_tokens,output_tokens,latency_ms);
            INSERT INTO obs_traces VALUES ('a','t1','passed',2), ('b','t2','give_up',0);
            INSERT INTO obs_spans VALUES ('b','generation','model',NULL,0,0,12),
                                         ('b','search','other',200,0,0,1),
                                         ('a','generation','model',200,3,2,8);
        """)
        first, second = observations(path)
        assert [c["status_code"] for c in first["calls"]] == [200]
        assert [c["status_code"] for c in second["calls"]] == [None]
        db.execute("INSERT INTO obs_spans VALUES ('orphan','generation','model',NULL,0,0,1)")
        db.commit()
        with pytest.raises(ValueError, match="缺少观测会话"):
            observations(path)
    finally:
        db.close()


def test_reject_changed_raw_bytes_even_when_json_data_are_equivalent(tmp_path):
    path = tmp_path / "pair.json"
    path.write_bytes(b"{}")
    digest = sha256(b"{}").hexdigest()
    assert checked(path, digest) == b"{}"
    path.write_bytes(b"{}\n")
    with pytest.raises(ValueError, match="输入指纹"):
        checked(path, digest)
