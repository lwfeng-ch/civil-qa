import sqlite3
from dataclasses import asdict
from types import SimpleNamespace

import pytest


def test_eval_item_matches_legacy():
    from app import eval as ev
    from app.judge import must_not_kind
    from tests.test_eval_jobs import answer

    item = {"id": "one", "question": "问题", "category": "single"}
    engine = SimpleNamespace(run=lambda question, **kw: answer(question, on_event=lambda _: None))
    result = ev.run_eval(None, items=[item], engine_factory=lambda _: engine)
    row, judged = ev.evaluate_item(item, engine, must_not_kind([item]), "logs", False)
    assert row == result["rows"][0] and judged.status == "passed"


def test_eval_prefix_equals_full_judgments():
    from app.eval_report import aggregate
    from app.judge import judge, summarize

    records = []
    judgments = []
    for i, (status, answerable) in enumerate([("passed", True), ("passed", False), ("error", True)]):
        item = {"id": str(i), "category": "single", "answerable": answerable}
        jr = judge(item, status=status, answer="实质性回答", citations=[str(x) for x in range(5)])
        judgments.append(jr)
        row = dict(id=item["id"], status=status, rounds=2, tokens=20, elapsed=0.2, blocked=False, level="L1")
        records.append((row, asdict(jr)))
        summary = aggregate(records, "normal", "text")
        expected = summarize(judgments)
        assert {k: summary[k] for k in expected} == expected
        assert summary["completion_rate_denominator"] == i + 1
    assert summary["n_ok_needs_review"] == 1
    assert aggregate([], "auto", "text")["completion_rate"] is None


def test_information_is_not_a_failure_reason():
    from app.eval_analysis import samples
    from app.eval_report import aggregate, render
    from app.judge import judge

    item = dict(id="T77", category="refuse", answerable=False)
    checks = ["refs:2", "scope:范围", "chain:hint", "structure:hint"]
    jr = judge(item, status="passed", answer="实质作答", citations=[], checks=checks)
    row = dict(id="T77", question="问题", answer="实质作答", status="passed", ok=None, review_required=True,
               execution_failure=False, failure_types=checks, rounds=1, tokens=20, elapsed=.2, blocked=False)
    summary = aggregate([(row, asdict(jr))], "normal", "text")
    run = dict(id="batch", set_name="三题", version="v", started_at=0, elapsed_s=.2, total=1,
               mode="normal", driver="fake", model="normal")
    markdown = render(run, summary, [row])
    assert "T77" in markdown and "待复核" in markdown
    assert all(code not in markdown for code in checks)
    assert summary["failure_type_counts"]["refs:2"] == 1
    assert summary["defect_counts"] == {}
    assert samples([row])[0]["failure_types"] == []
    assert samples([dict(row, failure_types=checks + ["gate:idle_loop"])])[0]["failure_types"] == ["gate:idle_loop"]


def test_stripped_refs_are_auditable_without_turning_a_pass_into_a_failure():
    from app.eval_analysis import samples
    from app.eval_report import aggregate, render
    from app.judge import judge, rederive_row

    records = []
    for name, status, extra in [('ok', 'passed', []), ('both', 'passed', ['gate:transport_failure']),
                                 ('stop', 'give_up', ['all_dangling'])]:
        checks = ['refs:4', 'dangling_stripped:2', *extra]
        jr = judge(dict(id=name, category='single'), status=status, answer='已核实', citations=['A'], checks=checks)
        row = dict(jr.to_row(), question='提问', answer='已核实', checks=checks, rounds=1, tokens=20,
                   elapsed=0.2, blocked=False)
        records.append((row, asdict(jr)))
    rows = [row for row, _ in records]
    assert [row['execution_failure'] for row in rows] == [False, True, True]
    assert [row['stripped_count'] for row in rows] == [2, 2, 0]
    assert rows[0]['failure_types'] == ['refs:4', 'dangling_stripped:2']
    assert rederive_row(rows[0])['stripped_count'] == 2
    summary = aggregate(records, 'normal', 'text')
    assert summary['attribution_version'] == 'v2'
    assert summary['n_execution_failure'] == 2 and summary['n_gate_failure'] == 1
    assert summary['failure_type_counts']['dangling_stripped:2'] == 3
    assert summary['defect_counts']['dangling_stripped:2'] == 1
    assert (summary['n_stripped_items'], summary['n_stripped_refs']) == (2, 4)
    picked = samples(rows)
    assert picked[0]['stripped_count'] == 2 and picked[0]['failure_types'] == []
    assert picked[1]['failure_types'] == ['gate:transport_failure']
    run = dict(id='r', set_name='测试', version='v', started_at=0, elapsed_s=1, total=3,
               mode='normal', driver='fake', model='normal')
    report = render(run, summary, rows)
    corrected = next(line for line in report.splitlines() if line.startswith('- ok ·'))
    assert '剔除' in corrected and '执行失败' not in corrected
    assert '剔除' in report and '4 处' in report


def test_correction_total_counts_each_record_but_only_one_question():
    from app.judge import judge, summarize

    jr = judge(dict(id='A'), status='passed', answer='答复', citations=['A'], checks=['dangling_stripped:2'] * 2)
    summary = summarize([jr])
    assert summary['n_stripped_refs'] == 4
    assert summary['n_stripped_items'] == summary['failure_type_counts']['dangling_stripped:2'] == 1


def test_old_judgments_remain_immutable_in_mixed_runs():
    from app.eval_report import aggregate
    from app.judge import judge

    jr = judge(dict(id='a', category='single'), status='passed', answer='答复', citations=['A'],
               checks=['dangling_stripped:1'])
    row = dict(jr.to_row(), rounds=1, tokens=10, elapsed=0.1, blocked=False)
    old = dict(asdict(jr), execution_failure=True)
    old.pop('stripped_count', None)
    old_row = dict(row, execution_failure=True)
    old_row.pop('stripped_count', None)
    summary = aggregate([(old_row, old), (row, asdict(jr))], 'normal', 'text')
    assert summary['attribution_version'] == 'mixed'
    assert summary['n_execution_failure'] == 1 and summary['n_stripped_items'] == 1
    assert summary['defect_counts'] == {'dangling_stripped:1': 1}
    assert old['execution_failure'] and 'stripped_count' not in old


@pytest.mark.parametrize('bad', ['dangling_stripped:0', 'dangling_stripped:-1', 'dangling_stripped:1x',
                                  'dangling_stripped:1:2', 'unknown_problem'])
def test_malformed_checks_and_unknown_failures_remain_visible(bad):
    from app.judge import judge

    jr = judge(dict(id='x'), status='passed', answer='答复', citations=['A'], checks=['dangling_stripped:1', bad])
    assert jr.execution_failure and jr.review_required
    assert jr.stripped_count == 1 and bad in jr.failure_types


def test_report_and_prefix_use_the_same_health_evidence():
    from app.eval_report import aggregate, render
    from app.judge import judge

    records = []
    for i, state in enumerate(['degraded', 'healthy', None]):
        jr = judge(dict(id=str(i), category='single'), status='passed', answer='回答', citations=['A'])
        row = dict(jr.to_row(), question='问题', answer='回答', rounds=1, tokens=1, elapsed=1.0, blocked=False)
        if state:
            row['retrieval_health'] = state
        records.append((row, asdict(jr)))
    assert aggregate(records[:1], 'auto', 'text')['retrieval_health_counts']['degraded'] == 1
    s = aggregate(records, 'auto', 'text')
    assert s['retrieval_health_counts'] == {'degraded': 1, 'healthy': 1, 'unknown': 1, 'disabled': 0, 'no_search': 0}
    run = dict(id='b', set_name='导出', version='v', started_at=0, elapsed_s=3, total=3,
               mode='auto', driver='fake', model='demo')
    report = render(run, s, [row for row, _ in records])
    assert '曾降级 1 题' in report and '未知 1 题' in report and '比较受限' in report


def test_actual_event_order_and_missing_turns():
    from app.eval_worker import Capture
    from app.eval import evaluate_item
    from tests.test_eval_jobs import answer

    def run(question, **kw):
        events = ["blocked"] if question == "first" else ["force_answer", "force_answer", "verify", "final"]
        for seq, event in enumerate(events):
            kw["on_event"](dict(event=event, seq=seq + 1, forced=True, raw_head="hidden", args={"key": "secret"}))
        return answer(question, on_event=lambda _: None)

    capture = Capture(lambda: SimpleNamespace(run=run))
    item = {"id": "a", "turns": ["first", "second"]}
    evaluate_item(item, capture, "text", "logs", False)
    a, b = capture.turns
    assert [e["event"] for e in a["events"]] == ["blocked"]
    assert [e["event"] for e in b["events"]] == ["force_answer", "force_answer", "verify", "final"]
    assert b["events"][2]["fields"]["forced"] is True
    assert "hidden" not in str(capture.turns) and "secret" not in str(capture.turns)
    assert a["trace_id"] != b["trace_id"]


def test_intent_projection_uses_real_event_contract():
    from app.eval_worker import Capture
    from app.retrieval.understanding import analyze
    from tests.test_eval_jobs import answer

    question = "房屋租赁合同解除后，房东拒退押金怎么办？"
    intent = analyze(question).to_dict()
    assert intent["domains"]

    def run(q, on_event):
        on_event(dict(event="intent", seq=2, **intent, raw_head="hidden"))
        return answer(q, on_event=lambda _: None)

    capture = Capture(lambda: SimpleNamespace(run=run))
    capture.run(question)
    fields = capture.turns[0]["events"][0]["fields"]
    assert fields["domains"] == [d["name"] for d in intent["domains"]]
    for name in ("top_domain", "route", "confidence", "chapters", "explicit_articles", "procedural"):
        assert fields[name] == intent[name]
    assert not {"question", "raw_head", "matched_terms", "chapter_scores"}.intersection(fields)


def test_accepted_observation_keeps_article_ids_without_original_payload():
    from app.eval_worker import Capture
    from tests.test_eval_jobs import answer

    def run(question, **kwargs):
        kwargs['on_event'](dict(event='observation', seq=1, new=1, total=2, kept=['A'], dropped=['B'],
                                items=[{'text': 'hidden'}]))
        return answer(question, on_event=lambda _: None)

    capture = Capture(lambda: SimpleNamespace(run=run))
    capture.run('question')
    assert capture.turns[0]['events'][0]['fields'] == {'new': 1, 'total': 2, 'kept': ['A'], 'dropped': ['B']}


@pytest.mark.parametrize("enabled", [False, True])
def test_eval_private_trace_keeps_public_trace(tmp_path, enabled):
    from app.observe import configure, disable
    from app.observe.context import private_evaluation, trace
    from app.observe.recorder import external_call
    from app.loop.trace import Tracer

    path = tmp_path / "events.jsonl"
    db = tmp_path / "obs.db"
    if enabled:
        configure(db)
    try:
        seen = []
        with private_evaluation(), trace("eval", kind="eval", question="PRIVATE_CANARY"):
            Tracer(path, on_event=seen.append, source="eval").event("blocked", reason="PRIVATE_CANARY")
            with external_call("private", request={"input": "PRIVATE_CANARY"}) as call:
                call.respond(status_code=200, body={"text": "PRIVATE_CANARY"})
        Tracer(path).event("public")
        assert len(seen) == 1 and "PRIVATE_CANARY" not in path.read_text(encoding="utf-8")
        with external_call("ordinary") as call:
            call.respond(status_code=200, body={"text": "normal"})
        if enabled:
            with sqlite3.connect(db) as conn:
                assert conn.execute("select count(*) from obs_traces").fetchone()[0] == 1
                assert "PRIVATE_CANARY" not in "".join(conn.iterdump())
    finally:
        disable()


def test_trend_filters_owner_version_mode_driver(tmp_path):
    from app.eval_store import Store

    store = Store(tmp_path / "eval.db")
    try:
        with store.db(write=True) as db:
            for i, values in enumerate(
                [
                    (1, "v", "auto", "real"),
                    (2, "v", "auto", "real"),
                    (1, "w", "auto", "real"),
                    (1, "v", "normal", "fake"),
                    (1, "v", "auto", "fake"),
                ]
            ):
                db.execute(
                    """insert into eval_runs (id,creator_id,version,mode,driver,request_id,set_id,set_name,
                              items_json,model,profile_hash,must_not_kind,status,total,started_at,updated_at,summary_json)
                              values(?,?,?,?,?,?,'builtin','x','[]','test','hash','text','completed',1,0,0,'{}')""",
                    (str(i), *values, str(i)),
                )
        assert [r["id"] for r in store.snapshot(1, "0", 0)["trend"]] == ["0"]
    finally:
        store.close()
