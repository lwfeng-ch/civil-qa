"""Synthetic fixtures only. No API, model, or live experiment directory."""

from hashlib import sha256
import json

import pytest

from scripts import summarize_ranked_pilot as pilot


def dump(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False).encode())


def make_record(item, pos, arm):
    qs = item.get("turns") or [item["question"]]
    cited = ["a"] if arm == "baseline" else ["a", "b"]
    details = [dict(question=q, answer="测试交付", status="passed", citations=cited) for q in qs]
    turns = [dict(status="passed", cited=cited, checks=[], searches=0, layers=[], health="no_search") for _ in qs]
    flags = dict(pilot.FLAGS, CIVIL_QA_RANKED_BRIEF=arm == "ranked")
    row = dict(id=item["id"], category=item["category"], turn_details=details, experiment_flags=flags,
               status="passed", question=item["question"], answer="测试交付", all_turns_passed=True,
               gold=["a", "b"], citations=cited, precision=1, recall=len(cited) / 2)
    call = dict(model=pilot.MODEL, input_tokens=7, output_tokens=3, status_code=200)
    first = (pos % 2 == 1) == (arm == "baseline")
    return dict(row=row, position=pos, mode=arm, calls=[call] * len(qs), turns=turns, measured=len(qs) * 10,
                retrieval_health="no_search", start=f"2026-12-31T01:{pos:02d}:0{0 if first else 5}", elapsed=1.0)


@pytest.fixture
def run(tmp_path, monkeypatch):
    data = tmp_path / "synthetic.jsonl"
    pairs = tmp_path / "pairs"
    pairs.mkdir()
    items = []
    for pos, qid in enumerate(pilot.IDS, 1):
        item = dict(id=qid, category="single", question=qid, gold_articles=["a", "b"])
        if pos in (1, 5):
            item.update(category="multi", turns=[qid, qid + "2"])
        elif pos in (2, 4):
            item.update(category="adversarial")
        elif pos == 6:
            item.update(category="cross")
        items.append(item)
        for arm in pilot.ARMS:
            dump(pairs / f"{qid}-{arm}.json", make_record(item, pos, arm))
    data.write_bytes(b"\n".join(json.dumps(item).encode() for item in items))
    settings = tmp_path / "settings.json"
    dump(settings, {"synthetic": True})
    monkeypatch.setattr(pilot, "SETTINGS_SHA", sha256(settings.read_bytes()).hexdigest())
    monkeypatch.setattr(pilot, "DATA_SHA", sha256(data.read_bytes()).hexdigest())
    monkeypatch.setattr(pilot, "WORK", tmp_path)
    monkeypatch.setattr(pilot, "DATA", data)
    monkeypatch.setattr(pilot, "REPORT", tmp_path / "reports" / "test")
    return lambda: pilot.summarize(tmp_path, data)


def test_full_paired_results_and_replay(run, capsys):
    report = run()
    assert report["paired"] == 10 and report["eligible"] is True
    assert report["errors"] == []
    assert [g["ranked"]["n"] for g in report["groups"].values()] == [5, 2, 1, 2]
    assert report["paired_totals"]["baseline"]["recall"] == 0.5
    assert report["paired_totals"]["ranked"] == dict(
        n=10, primary=10, passed_hit=10, passed=10, turns=12, turns_passed=12,
        precision=1, recall=1, calls=12, successful=12, tokens=120)
    assert "测试交付" not in json.dumps(report, ensure_ascii=False)
    pilot.main([])
    assert capsys.readouterr().out == pilot.markdown(report)
    assert not pilot.REPORT.parent.exists()
    pilot.main(["--write"])
    pilot.main(["--check"])
    md = pilot.REPORT.with_suffix(".md")
    md.write_bytes(b"preserve")
    with pytest.raises(SystemExit):
        pilot.main(["--check"])
    with pytest.raises(SystemExit):
        pilot.main(["--write"])
    assert md.read_bytes() == b"preserve"


def test_first_failure_is_not_an_all_turn_pass(run):
    path = pilot.WORK / "pairs/T58-ranked.json"
    r = json.loads(path.read_bytes())
    r["turns"][0]["status"] = r["row"]["turn_details"][0]["status"] = "degraded"
    r["row"]["all_turns_passed"] = False
    dump(path, r)
    report = run()
    ranked = report["paired_totals"]["ranked"]
    assert ranked["passed"] == ranked["primary"] == ranked["passed_hit"] == 9
    assert ranked["recall"] == 1 and ranked["turns_passed"] == 11
    assert report["eligible"] is False


def test_empty_cites_count_as_zero_and_block_precision_drop(run):
    path = pilot.WORK / "pairs/T92-ranked.json"
    r = json.loads(path.read_bytes())
    r["turns"][0]["cited"] = r["row"]["turn_details"][0]["citations"] = []
    r["row"].update(citations=[], precision=None, recall=0)
    dump(path, r)
    report = run()
    ranked = report["paired_totals"]["ranked"]
    assert ranked["recall"] == ranked["precision"] == 0.9
    assert ranked["primary"] == 9 and ranked["passed"] == 10
    assert report["eligible"] is False


def test_missing_arm_excluded_and_never_imputed(run):
    (pilot.WORK / "pairs/T58-ranked.json").unlink()
    report = run()
    assert report["eligible"] is None and report["paired"] == 9
    assert report["observed"]["baseline"]["n"] == 10
    assert report["paired_totals"]["baseline"]["n"] == 9
    assert "T58 ranked 缺失" in pilot.markdown(report)
    empty = pilot.summarize(pilot.WORK / "missing", pilot.DATA)
    assert empty["paired"] == 0 and empty["eligible"] is None
    assert empty["paired_totals"]["ranked"]["precision"] is None
    assert "无可用记录" in pilot.markdown(empty)


def test_status_unknown_is_not_an_http_success_or_an_imputed_answer_failure(run):
    path = pilot.WORK / "pairs/T58-ranked.json"
    r = json.loads(path.read_bytes())
    r["calls"].append(dict(model=pilot.MODEL, input_tokens=0, output_tokens=0, status_code=None))
    dump(path, r)
    report = run()
    ranked = report["paired_totals"]["ranked"]
    assert ranked["calls"] == 13 and ranked["successful"] == 12 and ranked["primary"] == 10
    assert "T58 ranked 有 1 次尝试未记录 HTTP 状态" in pilot.markdown(report)


def test_no_http_200_retains_delivery_and_only_consecutive_failures_interrupt(run):
    for arm in pilot.ARMS:
        path = pilot.WORK / f"pairs/T58-{arm}.json"
        r = json.loads(path.read_bytes())
        for call in r["calls"]:
            call["status_code"] = None
        dump(path, r)
        report = run()
        assert report["paired"] == 10
        assert report["warnings"]
        if arm == "baseline":
            assert report["eligible"] is True and not report["errors"]
        else:
            assert report["eligible"] is None and "连续两个" in report["errors"][0]


@pytest.mark.parametrize("conflict", ["search", "turn", "overall", "no_search", "count"])
def test_retrieval_health_must_match_each_layer_turn_and_record(run, conflict):
    path = pilot.WORK / "pairs/T58-ranked.json"
    r = json.loads(path.read_bytes())
    fallback = dict(retrieval_status="degraded", vector_status="healthy", rerank_status="low_spread")
    ok = dict(retrieval_status="healthy", vector_status="healthy", rerank_status="too_few_candidates")
    r["turns"][0].update(health="degraded", searches=2, layers=[fallback, ok])
    r["retrieval_health"] = "degraded"
    dump(path, r)
    valid = run()
    assert valid["eligible"] is True and valid["pairs"][0]["ranked"]["retrieval_health"] == "degraded"
    if conflict == "search":
        fallback["retrieval_status"] = "healthy"
    elif conflict == "turn":
        r["turns"][0]["health"] = "healthy"
    elif conflict == "overall":
        r["retrieval_health"] = "healthy"
    elif conflict == "no_search":
        r["turns"][1]["health"] = "healthy"
    else:
        r["turns"][0]["searches"] = 1
    dump(path, r)
    report = run()
    assert report["eligible"] is None and report["paired"] == 9
    assert "T58 ranked" in report["errors"][0]


@pytest.mark.parametrize("field", ["mode", "gold", "flags", "trace", "model", "usage", "order", "wrong_type"])
def test_reject_malformed_or_inconsistent_records(run, field):
    path = pilot.WORK / "pairs/T58-ranked.json"
    r = json.loads(path.read_bytes())
    if field == "mode":
        r["mode"] = "baseline"
    elif field == "gold":
        r["row"]["gold"] = ["x"]
    elif field == "flags":
        r["row"]["experiment_flags"]["CIVIL_QA_RANKED_BRIEF"] = False
    elif field == "trace":
        r["turns"][0]["cited"] = []
    elif field == "model":
        r["calls"][0]["model"] = "simulated"
    elif field == "usage":
        r["measured"] += 1
    elif field == "order":
        r["start"] = "2026-12-31T01:01:00"
    elif field == "wrong_type":
        r["row"] = []
    dump(path, r)
    report = run()
    assert report["eligible"] is None and report["paired"] == 9
    assert "T58" in report["errors"][0]


@pytest.mark.parametrize("trigger", ["pause", "429", "manifest", "duplicate"])
def test_interruptions_do_not_promote_complete_pairs(run, trigger):
    if trigger == "pause":
        (pilot.WORK / "pause").touch()
    elif trigger == "429":
        path = pilot.WORK / "pairs/T58-ranked.json"
        r = json.loads(path.read_bytes())
        r["calls"][0]["status_code"] = 429
        dump(path, r)
    elif trigger == "manifest":
        dump(pilot.WORK / "settings.json", {})
    else:
        dump(pilot.WORK / "pairs/T58-ranked-copy.json", {})
    report = run()
    assert report["eligible"] is None and report["errors"]
    assert report["paired"] == 10
