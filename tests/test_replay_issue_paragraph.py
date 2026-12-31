import pytest

from scripts import replay_issue_paragraph as replay


SOURCE = "《示例法》#第1条"
OTHER = "《示例法》#第2条"
TEXT = "寄存人可以随时领取保管物。"
DRAFT = "寄存人可以随时领取保管物。依《示例法》第1条，另有约定时应当核实。"
FLAG = dict(reason="uncited", clause=1, cited=[], candidates=[SOURCE])


def sample(body=DRAFT, findings=None):
    decision = dict(event="decision", tool="submit_answer", valid=True, args={"answer": body}, seq=3)
    verify = dict(event="verify", step="issue_gap", status="retry", checks=["refs:1", "issue_gap"], seq=4,
                  stripped=[], attempt=1, issue_review={"findings": [FLAG] if findings is None else findings})
    return decision, verify


def one(events, status="give_up"):
    return replay.assess_turn(events, {SOURCE: TEXT, OTHER: "其他条件。"}, status, 1)


def test_approve_only_original_uncited_findings_and_keep_original_terminal():
    s = one(sample())
    event = s["reviews"][0]
    assert event["linked"] == [FLAG] and event["kept"] == [] and event["all_triggers_linked"]
    totals = replay.summarize_turns([s])
    assert totals["flags"] == totals["linked"] == totals["gap_events_all_triggers_linked"] == 1
    assert totals["give_up_turns_with_all_triggers_linked"] == 1
    assert s["status"] == "give_up"


def test_mixed_reason_is_kept_and_later_unaddressed_is_advisory():
    mixed = dict(reason="unseen", cited=[OTHER], candidates=[])
    event = one(sample(findings=[FLAG, mixed]))["reviews"][0]
    assert event["linked"] == [FLAG] and event["kept"] == [mixed] and not event["all_triggers_linked"]
    later = dict(reason="unaddressed", issue=2, cited=[], candidates=[SOURCE])
    d, v = sample(findings=[FLAG, later])
    v["attempt"] = 2
    assert one([d, v])["reviews"][0]["all_triggers_linked"]


@pytest.mark.parametrize("kind", ["other_tool", "missing_args", "forced", "trimmed", "bad_strip", "bad_clause",
                                  "clause_already_cited", "no_source_match", "reuse"])
def test_unrecoverable_never_counts_as_prevented_retry(kind):
    d, v = sample()
    events = [d, v]
    if kind == "other_tool":
        d["tool"] = "submit_plan"
    if kind == "missing_args":
        d["args"] = {}
    if kind == "forced":
        v.update(forced=True)
    if kind == "trimmed":
        events.insert(1, dict(event="ref_trim"))
    if kind == "bad_strip":
        v["stripped"] = ["《示例法》第9条"]
    if kind == "bad_clause":
        v["issue_review"]["findings"] = [dict(FLAG, clause=6)]
    if kind == "clause_already_cited":
        d["args"]["answer"] = "依《示例法》第1条，" + DRAFT
    if kind == "no_source_match":
        d["args"]["answer"] = "出租人应当将房屋钥匙交给远道而来的租客。"
    if kind == "reuse":
        events.append(dict(v, seq=5))
    event = one(events)["reviews"][-1]
    assert event["unresolved"] and not event["all_triggers_linked"] and not event["linked"]


def test_strip_refs_uses_frozen_verifier_cleanup():
    d, v = sample("《示例法》第9条" + DRAFT)
    v["stripped"] = ["《示例法》第9条"]
    v["checks"].append("dangling_stripped:1")
    assert one([d, v])["reviews"][0]["linked"] == [FLAG]


def test_cross_paragraph_and_empty_review():
    d, v = sample(DRAFT.replace("。依", "。\n依"))
    assert one([d, v])["reviews"][0]["kept"] == [FLAG]
    d, v = sample(findings=[])
    v.update(step="pass", status="pass", checks=["refs:1"])
    assert replay.summarize_turns([one([d, v], "passed")])["reviews"] == 1
