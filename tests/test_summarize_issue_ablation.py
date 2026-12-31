"""Synthetic factorial records. No live endpoint, settings file or evaluation set."""
from hashlib import sha256
import json
import sqlite3

import pytest

from scripts import summarize_issue_ablation as report


def save(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False).encode())
    return sha256(path.read_bytes()).hexdigest()


def sample(item, pos, arm, slot):
    questions = item.get("turns") or [item["question"]]
    cited = ["a", "b"] if arm in {"both", "guide"} else ["a"]
    flags = dict(report.pilot.FLAGS, CIVIL_QA_RANKED_BRIEF=False,
                 CIVIL_QA_ISSUE_CHECK=arm in {"check", "both"}, CIVIL_QA_ISSUE_GUIDE=arm in {"guide", "both"})
    details = [dict(question=q, answer="测试正文", citations=cited, status="passed") for q in questions]
    row = dict(id=item["id"], category=item["category"], experiment_flags=flags, gold=["a", "b"],
               question=item["question"], turn_details=details, answer="测试正文", all_turns_passed=True,
               status="passed", citations=cited, precision=1, recall=len(cited) / 2)
    turns: list[dict] = []
    for i in range(len(details)):
        checks = []
        if arm == "both" and pos == 1 and i == 0:
            checks.append(dict(attempt=1, checks=[], status="retry", step="issue_gap", citations=["x"]))
        checks.append(dict(attempt=len(checks)+1, checks=[], status="pass", step="pass", citations=cited))
        turns.append(dict(verifications=checks, checks=[], searches=0, layers=[], health="no_search",
                          status="passed", cited=cited))
    call = dict(model=report.pilot.MODEL, input_tokens=8, output_tokens=2, latency_ms=4, status_code=200)
    n = sum(len(t["verifications"]) for t in turns)
    return dict(mode=arm, position=pos, row=row, turns=turns, calls=[call]*n, retrieval_health="no_search",
                start=f"2026-12-31T00:{pos:02d}:{slot*10:02d}", elapsed=1.123, measured=10*n)


def persist(work, records):
    for n in range(1, 5):
        batch = work / f"batch-{n}"
        (batch / "traces").mkdir(exist_ok=True, parents=True)
        (batch / "launched").touch()
        if n == 1:
            (batch / "http-200").touch()
        events: list[dict] = []
        calls: list[dict] = []
        for name, record in records.items():
            if (record["position"] - 1) % 4 + 1 != n:
                continue
            (work / "claims" / name).touch()
            (batch / (name + ".started")).touch()
            save(work / "pairs" / (name + ".json"), record)
            calls.extend(record["calls"])
            for i, (turn, d) in enumerate(zip(record["turns"], record["row"]["turn_details"], strict=True)):
                rows = [dict(event="start", question=d["question"])]
                rows.extend(dict(event="verify", **v) for v in turn["verifications"])
                for event in rows:
                    if event.get("step") == "issue_gap":
                        event["issue_review"] = dict(visible=1, issues=[], findings=[dict(reason="uncited")])
                rows.append(dict(event="final", status="pass" if d["status"] == "passed" else d["status"],
                                 citations=d["citations"]))
                events.extend(dict(e, session=f"{name}-{i}", seq=j) for j, e in enumerate(rows, 1))
        (batch / "traces/traces.eval.jsonl").write_bytes(b"\n".join(json.dumps(e).encode() for e in events))
        db = sqlite3.connect(batch / "OBS.db")
        try:
            db.execute("CREATE TABLE obs_spans (type,model,input_tokens,output_tokens,latency_ms,status_code)")
            db.executemany("INSERT INTO obs_spans VALUES ('generation',:model,:input_tokens,:output_tokens,"
                           ":latency_ms,:status_code)", calls)
            db.commit()
        finally:
            db.close()


@pytest.fixture
def run(tmp_path, monkeypatch):
    work = tmp_path / "trial"
    (work / "pairs").mkdir(parents=True)
    (work / "claims").mkdir()
    data = tmp_path / "synthetic.jsonl"
    items, records = [], {}
    for pos, qid in enumerate(report.pilot.IDS, 1):
        item = dict(id=qid, question=qid, category="single", gold_articles=["a", "b"])
        if pos in (1, 5):
            item.update(category="multi", turns=[qid, qid+"b"])
        items.append(item)
        for slot, arm in enumerate(report.ORDERS[(pos-1) % 4]):
            records[qid+"-"+arm] = sample(item, pos, arm, slot)
    data.write_bytes(b"\n".join(json.dumps(i).encode() for i in items))
    settings = dict(ids=report.pilot.IDS, workers=4, orders=report.ORDERS, model=report.pilot.MODEL,
                    data_sha=sha256(data.read_bytes()).hexdigest(), arms=report.expected_arms())
    monkeypatch.setattr(report, "WORK", work)
    monkeypatch.setattr(report, "DATA", data)
    monkeypatch.setattr(report, "DATA_SHA", settings["data_sha"])
    monkeypatch.setattr(report, "SETTINGS_SHA", save(work / "settings.json", settings))
    monkeypatch.setattr(report, "REPORT", tmp_path / "report")

    def compute(change=None):
        if change:
            change(records)
        persist(work, records)
        return report.summarize(work, data)
    return compute


def test_combined_results_and_preregistered_interaction(run, capsys):
    r = run()
    assert not r["errors"] and r["eligible"] is True and r["paired"] == 10
    both = r["observed"]["both"]
    assert both["turns"] == both["turns_passed"] == 12
    assert both["primary"] == 10 and both["recall"] == both["precision"] == 1
    assert both["retries"] == {"issue_gap": 1} and both["gap_turns"] == both["gap_then_pass"] == 1
    assert both["tokens"] == 130 and both["elapsed"] == 11.23
    assert [d["primary"] for d in r["contrasts"].values()] == [10, 10, 0, 0, 10, 0]
    assert r["contrasts"]["both-baseline"]["recall"] == 0.5
    assert r["pairs"][0]["both"]["turns"][0]["hits"] == 2
    assert "测试正文" not in json.dumps(r, ensure_ascii=False)
    report.main([])
    assert capsys.readouterr().out == report.markdown(r)
    assert not report.REPORT.with_suffix(".md").exists()


def test_retry_draft_is_not_final_and_first_turn_does_not_disappear(run):
    def fail(records):
        a = records["T58-both"]
        a["turns"][0].update(status="give_up", cited=[])
        a["turns"][0]["verifications"].pop()
        a["row"]["turn_details"][0].update(status="give_up", citations=[], answer="未交付")
        a["row"]["all_turns_passed"] = False
    r = run(fail)
    assert not r["errors"] and r["eligible"] is False
    assert r["observed"]["both"]["primary"] == 9
    assert r["observed"]["both"]["turns_passed"] == 11
    assert r["observed"]["both"]["gap_then_pass"] == 0
    assert r["pairs"][0]["both"]["turns"][0]["hits"] == 0


def test_empty_set_blocks_expansion_and_no_subset_decision(run):
    def empty(records):
        a = records["T01-both"]
        a["turns"][0].update(cited=[])
        a["turns"][0]["verifications"][0].update(citations=[])
        a["row"].update(citations=[], precision=None, recall=0)
        a["row"]["turn_details"][0].update(citations=[])
    r = run(empty)
    assert r["eligible"] is False and r["observed"]["both"]["precision"] == 0.9
    (report.WORK / "pairs/T01-both.json").unlink()
    r = report.summarize(report.WORK, report.DATA)
    assert r["paired"] == 9 and r["eligible"] is None and not r["contrasts"]
    assert r["observed"]["baseline"]["n"] == 10
    assert "T01 both" in report.markdown(r)


@pytest.mark.parametrize("field", ["flags", "model", "order", "gap", "retrieval", "gold", "status", "429"])
def test_invalid_record_cannot_qualify(run, field):
    def change(records):
        a = records["T58-guide"]
        if field == "flags":
            a["row"]["experiment_flags"]["CIVIL_QA_ISSUE_GUIDE"] = False
        if field == "model":
            a["calls"][0]["model"] = "wrong"
        if field == "order":
            a["start"] = records["T58-baseline"]["start"]
        if field == "gap":
            a["turns"][0]["verifications"][0].update(status="retry", step="issue_gap")
        if field == "retrieval":
            a["retrieval_health"] = "healthy"
        if field == "gold":
            a["row"]["gold"] = ["a"]
        if field == "status":
            a["row"]["all_turns_passed"] = False
        if field == "429":
            a["calls"][0]["status_code"] = 429
    r = run(change)
    assert r["eligible"] is None and r["errors"] and not r["contrasts"]


@pytest.mark.parametrize("artifact", ["settings.json", "batch-2/OBS.db", "batch-4/traces/traces.eval.jsonl",
                                     "batch-2/T92-guide.started", "claims/T43-both", "batch-1/http-200"])
def test_missing_artifacts(run, artifact):
    run()
    (report.WORK / artifact).unlink()
    r = report.summarize(report.WORK, report.DATA)
    assert r["eligible"] is None and r["errors"]


def test_unknown_attempt_does_not_imply_http_success(run):
    r = run(lambda a: a["T58-baseline"]["calls"][0].update(status_code=None))
    assert r["warnings"] and r["observed"]["baseline"]["successful"] == 10
    assert r["eligible"] is True
    (report.WORK / "pause").touch()
    assert report.summarize(report.WORK, report.DATA)["eligible"] is None


def test_issue_polarity_is_counted_from_trace_only(run):
    run()
    path = report.WORK / "batch-1/traces/traces.eval.jsonl"
    rows = list(map(json.loads, path.read_bytes().splitlines()))
    gap = next(e for e in rows if e.get("step") == "issue_gap")
    gap["issue_review"] = dict(visible=1, issues=[], findings=[dict(reason="polarity")])
    path.write_bytes(b"\n".join(json.dumps(e).encode() for e in rows))
    r = report.summarize(report.WORK, report.DATA)
    assert r["errors"] == [] and r["observed"]["both"]["findings"] == {"polarity": 1}
    gap["issue_review"]["findings"] = []
    path.write_bytes(b"\n".join(json.dumps(e).encode() for e in rows))
    assert report.summarize(report.WORK, report.DATA)["eligible"] is None
    gap["issue_review"]["findings"] = [dict(reason="polarity")]
    gap["checks"] = ["inconsistent"]
    path.write_bytes(b"\n".join(json.dumps(e).encode() for e in rows))
    assert report.summarize(report.WORK, report.DATA)["eligible"] is None


@pytest.mark.parametrize(("seconds", "valid"), [(10.005, True), (10.020, False)])
def test_clock_resolution_does_not_excuse_real_overlap(run, seconds, valid):
    r = run(lambda records: records["T58-baseline"].update(elapsed=seconds))
    assert (r["eligible"] is True) == valid
