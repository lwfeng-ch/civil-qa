"""Synthetic paired records only. No test data, provider or live OBS access."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

import pytest

from scripts import summarize_nim_delivery as audit


def save(path, data):
    path.write_bytes(json.dumps(data, ensure_ascii=False).encode())
    return sha256(path.read_bytes()).hexdigest()


def record(item, pos, arm, slot):
    revised = arm == "revised"
    flags = dict(audit.pilot.FLAGS, CIVIL_QA_RANKED_BRIEF=False, CIVIL_QA_ISSUE_GUIDE=False,
                 CIVIL_QA_ISSUE_CHECK=revised, CIVIL_QA_ISSUE_MIXED=revised, CIVIL_QA_ISSUE_PARAGRAPH=revised)
    details, turns, calls = [], [], []
    for i, question in enumerate(audit.pilot.questions(item)):
        cited = ["a", "b"] if revised else ["a"]
        if pos == 1 and revised:
            cited = ["a"] if not i else ["b"]
        details.append(dict(status="passed", question=question, answer="模拟交付", citations=cited))
        checks = []
        if revised and pos == 1 and not i:
            checks.append(dict(attempt=1, status="retry", step="issue_gap", checks=["issue_gap"], citations=["z"]))
        checks.append(dict(attempt=len(checks)+1, status="pass", step="pass", checks=[], citations=cited))
        layer = dict(retrieval_status="healthy", vector_status="healthy", rerank_status="healthy")
        turns.append(dict(cited=cited, status="passed", searches=1, layers=[layer], health="healthy",
                          checks=[], verifications=checks))
        calls.append(dict(model=audit.pilot.MODEL, status_code=200, input_tokens=7, output_tokens=4, latency_ms=12))
    refs = sorted({ref for t in details for ref in t["citations"]})
    row = dict(id=item["id"], category=item["category"], question=item["question"], status="passed",
               all_turns_passed=True, answer="模拟交付", turn_details=details, citations=refs, gold=["a", "b"],
               recall=len(refs)/2, precision=1, experiment_flags=flags)
    return dict(position=pos, mode=arm, row=row, turns=turns, calls=calls, measured=11*len(calls),
                start=f"2027-01-01T00:{pos:02d}:{slot*10:02d}", elapsed=1.2, retrieval_health="healthy")


def persist(work, records, lane):
    batch = work / f"batch-{lane}"
    (batch / "traces").mkdir(parents=True)
    (batch / "launched").touch()
    if lane == 1:
        (batch / "http-200").touch()
    events = []
    with closing(sqlite3.connect(batch / "OBS.db")) as db:
        db.execute("CREATE TABLE obs_traces(id,session_id,status,citations)")
        db.execute("CREATE TABLE obs_spans(trace_id,type,model,status_code,input_tokens,output_tokens,latency_ms)")
        for name, rec in records.items():
            if (rec["position"]-1) % 4 + 1 != lane:
                continue
            (batch / (name + ".started")).touch()
            (work / "claims" / name).touch()
            save(work / "pairs" / (name + ".json"), rec)
            for i, (turn, detail) in enumerate(zip(rec["turns"], rec["row"]["turn_details"], strict=True)):
                session = f"{name}-{i}"
                db.execute("INSERT INTO obs_traces VALUES(?,?,?,?)", (session, session, turn["status"], len(turn["cited"])))
                db.execute("INSERT INTO obs_spans VALUES(:trace_id,'generation',:model,:status_code,:input_tokens,"
                           ":output_tokens,:latency_ms)", dict(rec["calls"][i], trace_id=session))
                stage = rec["position"] % 3 if rec["mode"] == "baseline" else 2
                rows = [dict(event="start", question=detail["question"]),
                        dict(event="search", hits=["a", "b"] if stage else ["a"]),
                        dict(event="observation", kept=["a", "b"] if stage == 2 else ["a"])]
                for v in turn["verifications"]:
                    event = dict(event="verify", **v)
                    if rec["mode"] == "revised":
                        findings = [dict(reason="mixed_weak")] if v["step"] == "issue_gap" else []
                        event["issue_review"] = dict(findings=findings, paragraph_linked=[])
                    rows.append(event)
                terminal = "pass" if turn["status"] == "passed" else turn["status"]
                rows.append(dict(event="final", status=terminal, citations=turn["cited"]))
                events.extend(dict(e, session=session, seq=n) for n, e in enumerate(rows, 1))
        db.commit()
    (batch / "traces/traces.eval.jsonl").write_bytes(b"\n".join(json.dumps(e).encode() for e in events))


@pytest.fixture
def run(tmp_path, monkeypatch):
    work = tmp_path / "batch"
    (work / "pairs").mkdir(parents=True)
    (work / "claims").mkdir()
    items, records = [], {}
    for pos, qid in enumerate(audit.IDS, 1):
        item = dict(id=qid, question=qid, category="single", gold_articles=["a", "b"])
        if pos in (1, 3):
            item.update(category="multi", turns=[qid, qid+"续问"])
        items.append(item)
        order = ("baseline", "revised") if pos % 2 else ("revised", "baseline")
        for slot, arm in enumerate(order):
            records[qid+"-"+arm] = record(item, pos, arm, slot)
    data = tmp_path / "synthetic.jsonl"
    data.write_bytes(b"\n".join(json.dumps(item).encode() for item in items))
    (work / "application.zip").write_bytes(b"synthetic")
    settings = dict(model=audit.pilot.MODEL, ids=audit.IDS, workers=4, arms=audit.expected_arms(),
                    snapshot_sha=sha256(b"synthetic").hexdigest(), app_sha="a", isolated_runner_sha="b",
                    runner_sha="c", registration_sha="d", recovery_sha="e",
                    data_sha=sha256(data.read_bytes()).hexdigest(), orders=audit.ORDERS)
    monkeypatch.setattr(audit, "WORK", work)
    monkeypatch.setattr(audit, "DATA", data)
    monkeypatch.setattr(audit, "REPORT", tmp_path / "test")
    monkeypatch.setattr(audit, "DATA_SHA", settings["data_sha"])
    monkeypatch.setattr(audit, "SETTINGS_SHA", save(work / "settings.json", settings))

    def compute(change=None):
        if change:
            change(records)
        for lane in range(1, 5):
            persist(work, records, lane)
        return audit.summarize(work, data)
    return compute


def test_stage_losses_and_per_question_union(run, capsys):
    result = run()
    assert result["errors"] == [] and result["eligible"] is True
    assert result["comparison"]["wins"] == result["paired"] == 10
    base, revised = (result["observed"][a] for a in audit.ARMS)
    assert base["primary"] == 0 and base["recall"] == 0.5 and base["precision"] == 1
    assert base["missing"] == dict(not_retrieved=3, not_kept=4, kept_unused=3)
    assert revised["references"] == dict(retrieved=20, kept=20, cited=20)
    assert revised["turns_passed"] == revised["turns_passed_hit"] == 12
    assert revised["primary"] == revised["passed_hit"] == 10
    assert revised["retries"] == {"issue_gap": 1} and revised["findings"] == {"mixed_weak": 1}
    assert revised["tokens"] == 132 and revised["input_tokens"] == 84 and revised["output_tokens"] == 48
    assert result["pairs"][0]["revised"]["turns"][0]["hits"] == 1
    assert "模拟交付" not in json.dumps(result, ensure_ascii=False)
    audit.main([])
    assert capsys.readouterr().out == audit.markdown(result)
    assert not audit.REPORT.with_suffix(".json").exists()
    audit.main(["--write"])
    audit.main(["--check"])
    with pytest.raises(audit.RecordError):
        audit.main(["--write"])
    audit.REPORT.with_suffix(".md").write_bytes(b"changed")
    with pytest.raises(audit.RecordError):
        audit.main(["--check"])


def test_first_turn_failure_survives_last_turn_pass_and_draft_is_not_delivered(run):
    def change(records):
        a = records["T58-revised"]
        a["turns"][0].update(status="degraded", cited=[])
        a["turns"][0]["verifications"].pop()
        a["row"]["turn_details"][0].update(status="degraded", citations=[])
        a["row"].update(all_turns_passed=False, citations=["b"], recall=0.5)
        a["calls"][0].update(status_code=None)
    result = run(change)
    assert not result["errors"] and result["warnings"] and result["eligible"] is False
    r = result["observed"]["revised"]
    assert r["passed"] == r["primary"] == 9 and r["turns_passed"] == 11
    assert r["http"] == {"200": 11, "unknown": 1} and r["gap_then_pass"] == 0
    assert result["pairs"][0]["revised"]["missing"] == ["a"]


def test_empty_citations_are_zero_and_precision_drop_blocks_expansion(run):
    def change(records):
        a = records["T92-revised"]
        a["turns"][0].update(cited=[])
        a["turns"][0]["verifications"][0].update(citations=[])
        a["row"]["turn_details"][0].update(citations=[])
        a["row"].update(citations=[], precision=None, recall=0)
    result = run(change)
    assert not result["errors"] and result["eligible"] is False
    assert result["observed"]["revised"]["precision"] == 0.9
    assert result["observed"]["revised"]["turns_passed_hit"] == 11


@pytest.mark.parametrize("fail_both", [False, True])
def test_one_http_failure_is_reported_but_two_consecutive_failures_stop_the_lane(run, fail_both):
    def change(records):
        for arm in audit.ARMS if fail_both else ["revised"]:
            failed = records["T92-" + arm]
            failed["calls"][0].update(status_code=500 if arm == "revised" else None, input_tokens=0, output_tokens=0)
            failed["measured"] = 0
            failed["turns"][0].update(status="degraded", cited=[], verifications=[])
            failed["row"]["turn_details"][0].update(status="degraded", citations=[])
            failed["row"].update(status="degraded", all_turns_passed=False, citations=[], precision=None, recall=0)
    result = run(change)
    assert result["obs"]["calls"] == 24 and result["obs"]["http"]["500"] == 1
    assert result["paired"] == 10 and result["warnings"]
    if fail_both:
        assert result["eligible"] is None and not result["comparison"]
        assert any("连续两单元" in message for message in result["errors"])
    else:
        assert result["eligible"] is False and not result["errors"]


def test_rejected_draft_needs_trace_findings(run):
    run()
    path = audit.WORK / "batch-1/traces/traces.eval.jsonl"
    events = list(map(json.loads, path.read_bytes().splitlines()))
    rejection = next(e for e in events if e.get("step") == "issue_gap")
    rejection["issue_review"]["findings"].clear()
    path.write_bytes(b"\n".join(json.dumps(event).encode() for event in events))
    result = audit.summarize(audit.WORK, audit.DATA)
    assert result["eligible"] is None and any("争点打回无依据" in error for error in result["errors"])


@pytest.mark.parametrize("artifact", ["batch-1/http-200", "batch-3/OBS.db", "batch-2/traces/traces.eval.jsonl",
                                     "claims/T58-revised", "batch-3/T01-baseline.started", "settings.json",
                                     "pairs/T58-revised.json", "application.zip"])
def test_missing_records_never_allow_subset_selection(run, artifact):
    run()
    (audit.WORK / artifact).unlink()
    r = audit.summarize(audit.WORK, audit.DATA)
    assert r["errors"] and r["eligible"] is None and not r["comparison"]
    if artifact.startswith("pairs/"):
        assert r["paired"] == 9 and r["observed"]["baseline"]["n"] == 10
        assert r["obs"]["calls"] == 24
    assert "不能" in audit.markdown(r)


@pytest.mark.parametrize("field", ["flags", "order", "usage", "terminal", "claims", "extra", "402", "pause", "obs"])
def test_drift_stops_decision(run, field):
    def change(records):
        a = records["T92-revised"]
        if field == "flags":
            a["row"]["experiment_flags"]["CIVIL_QA_ISSUE_MIXED"] = False
        if field == "order":
            a["start"] = records["T92-baseline"]["start"]
        if field == "usage":
            a["measured"] += 1
        if field == "402":
            a["calls"][0]["status_code"] = 402
    run(change)
    if field == "pause":
        (audit.WORK / "pause").touch()
    if field == "extra":
        (audit.WORK / "batch-1/T58-revised.invalid.json").touch()
    if field == "claims":
        (audit.WORK / "claims/extra").touch()
    if field == "terminal":
        path = audit.WORK / "batch-2/traces/traces.eval.jsonl"
        path.write_bytes(path.read_bytes().replace(b'"event": "final", "status": "pass"',
                                                  b'"event": "final", "status": "give_up"', 1))
    if field == "obs":
        with closing(sqlite3.connect(audit.WORK / "batch-2/OBS.db")) as db:
            db.execute("UPDATE obs_spans SET output_tokens=123 WHERE rowid=1")
            db.commit()
    r = audit.summarize(audit.WORK, audit.DATA)
    assert r["errors"] and r["eligible"] is None and not r["comparison"]
