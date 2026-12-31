import pytest

from scripts.replay_issue_decisions import compare_turn, delivery_metrics, summarize_scenario


def step(i, old, new, feedback="same"):
    return dict(attempt=i, old=old, new=new, same_feedback=feedback == "same", citations=["a"], body_sha="sha")


def test_stop_at_first_accepted_draft():
    row = compare_turn([step(1, "retry", "pass"), step(2, "retry", "pass")], "give_up", [], "prior")
    assert row["attempt"] == 1 and row["result"] == "passed" and row["change"] == "released"


def test_earlier_feedback_change_blocks_later_reuse():
    row = compare_turn([step(1, "retry", "retry", "other"), step(2, "retry", "pass")], "give_up", [], "prior")
    assert row["result"] == "unknown" and not row["citations"]
    assert compare_turn([step(1, "pass", "retry")], "passed", ["a"], "prior")["result"] == "unknown"


def test_history_change_censors_followup_and_retains_denominator():
    early = compare_turn([step(1, "retry", "pass")], "give_up", [], "prior")
    old = compare_turn([step(1, "pass", "pass")], "passed", ["a"], "sha")
    summary = summarize_scenario([dict(id="demo", gold=["a"], turns=[early, old])])
    assert summary["fixed_passed"] == 2 and summary["known_passed"] == 1
    assert summary["unknown"] == 1 and summary["primary_min"] == 0 and summary["primary_max"] == 1
    assert summary["n"] == 1


def test_identical_early_body_can_reuse_next_turn():
    early = compare_turn([step(1, "retry", "pass")], "passed", ["a"], "sha")
    summary = summarize_scenario([dict(id="demo", gold=["a"], turns=[early, early])])
    assert summary["unknown"] == 0 and summary["primary_min"] == 1


def test_original_terminal_change_raises():
    with pytest.raises(ValueError):
        compare_turn([step(1, "pass", "pass")], "give_up", [], "prior")


def test_missed_first_answer_blocks_complete_delivery():
    first = compare_turn([step(1, "retry", "retry")], "give_up", [], "empty")
    second = compare_turn([step(1, "retry", "pass")], "give_up", [], "empty")
    examples = [dict(id="q", gold=["a"], turns=[first, second])]
    assert delivery_metrics(examples, original=True)["precision"] == 0
    replay = delivery_metrics(examples, original=False)
    assert replay["hits"] == 1 and replay["recall"] == 1 and replay["primary"] == 0
    changed_first = [dict(id="q", gold=["a"], turns=[second, first])]
    assert delivery_metrics(changed_first, original=False) is None
