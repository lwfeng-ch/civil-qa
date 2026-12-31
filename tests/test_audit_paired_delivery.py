"""No archived answers or model are required for the delivery audit tests."""
from copy import deepcopy

import pytest

from scripts import audit_paired_delivery as audit


@pytest.fixture
def pair():
    # Two turns with distinct citations test the union, not just the last answer.
    row = dict(id="T1", category="multi", question="首问", answerable=True, gold=["a", "b"],
               status="passed", citations=["a", "b"], refusal_ok=None)
    turns = [dict(status="passed", cited=["a"]), dict(status="passed", cited=["a", "b"])]
    arms = [dict(position=1, mode=m, row=row.copy(), turns=deepcopy(turns)) for m in audit.MODES]
    return dict(n=1, settings=dict(ids=["T1"], model="local", data_sha="abc", judge_sha="xyz"), records=arms)


@pytest.mark.parametrize("failed_turn", [0, 1])
def test_hit_in_successful_turn_cannot_hide_interruption(pair, failed_turn):
    entry = pair["records"][0]
    entry["turns"][failed_turn] = dict(status="give_up", cited=[])
    entry["row"].update(status=entry["turns"][-1]["status"], citations=entry["turns"][1 - failed_turn]["cited"])
    result = audit.score(entry)
    assert result["last"] == (failed_turn == 0)
    assert result["hit"] and result["cover"] == (failed_turn == 0)
    assert not any(result[k] for k in ("all", "all_hit", "all_cover"))


def test_complete_delivery_needs_joint_not_last_turn_coverage(pair):
    entry = pair["records"][0]
    entry["turns"][1]["cited"] = ["b"]
    assert all(audit.score(entry)[k] for k in audit.METRICS)
    entry["row"]["gold"] = ["a", "b", "c"]
    assert audit.score(entry)["all_hit"] and not audit.score(entry)["all_cover"]


def test_refusals_stay_outside_gold_and_unknown_stays_unknown(pair):
    entry = pair["records"][0]
    entry["turns"] = [dict(status="passed", cited=[])]
    entry["row"].update(category="refuse", answerable=False, citations=[], gold=[])
    result = audit.score(entry)
    assert result["last"] and result["refusal_ok"] is None
    assert not result["cover"] and not result["hit"]


@pytest.mark.parametrize("bad", ["missing", "duplicate", "unknown", "position", "turns", "last", "union",
                                 "status", "gold", "question", "manifest", "truth"])
def test_rejects_misaligned_pairs_before_comparison(pair, bad):
    other = deepcopy(pair)
    entry = other["records"][0]
    if bad == "missing":
        other["records"].pop()
    elif bad == "duplicate":
        other["records"].append(entry)
    elif bad == "unknown":
        entry["mode"] = "unknown"
    elif bad == "position":
        entry["position"] = 2
    elif bad == "turns":
        entry["turns"].pop()
    elif bad == "last":
        entry["row"]["status"] = "give_up"
    elif bad == "union":
        entry["row"]["citations"] = ["b"]
    elif bad == "status":
        entry["turns"][0]["status"] = "unknown"
    elif bad == "gold":
        entry["row"]["gold"] = ["different"]
    elif bad == "question":
        for x in other["records"]:
            x["row"]["question"] = "另题"
    elif bad == "manifest":
        other["settings"]["data_sha"] = "changed"
    else:
        entry["row"]["answerable"] = False
    with pytest.raises(ValueError):
        audit.align(pair, other)


def test_pair_by_id_and_mode_independently_of_archive_order(pair):
    other = deepcopy(pair)
    other["records"].reverse()
    arms = audit.align(pair, other)
    assert len(arms) == 4 and all(list(arm) == ["T1"] for arm in arms.values())


def test_exact_two_sided_mcnemar_and_seeded_paired_bootstrap():
    diffs = [1] * 6 + [0] * 4
    result = audit.paired(diffs)
    assert result == audit.paired(diffs)
    assert result["p"] == 2 / 64 and result["delta"] == 0.6
    assert result["left_only"] == 6 and result["right_only"] == 0
    assert result["low"] < result["delta"] < result["high"]
    reverse = audit.paired([-d for d in diffs])
    assert reverse["p"] == result["p"] and reverse["delta"] == -result["delta"]
    assert reverse["low"] == -result["high"] and reverse["high"] == -result["low"]
    identical = audit.paired([0, 0, 0])
    assert identical["p"] == 1 and identical["low"] == identical["high"] == 0


def test_fingerprint_and_report_guard(tmp_path):
    path = tmp_path / "frozen.json"
    path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="SHA-256"):
        audit.load(path, "bad")
    with pytest.raises(ValueError):
        audit.save(path, "other", check=False)
    with pytest.raises(ValueError):
        audit.save(path, "other", check=True)
    assert path.read_bytes() == b"{}"
    audit.save(path, "{}", check=True)


def test_all_turn_denominators_and_delta_direction(monkeypatch):
    monkeypatch.setattr(audit, "DRAWS", 100)
    rows = {}
    for category, count in dict(single=48, multi=20, adversarial=12, cross=8, refuse=12).items():
        for i in range(count):
            rows[f"{category}-{i}"] = dict.fromkeys(audit.METRICS, True)
            rows[f"{category}-{i}"].update(category=category, refusal_ok=None)
    arms = {name: deepcopy(rows) for name in ("二轮循环", "二轮固定", "四轮循环", "四轮固定")}
    arms["四轮循环"]["multi-0"].update({"all": False, "all_hit": False, "all_cover": False})
    result = audit.summarize(arms)
    assert result["有参考题"]["counts"]["四轮循环"]["all_hit"] == 87
    multi = result["其中多轮题"]
    assert multi["counts"]["四轮循环"]["last"] == 20
    assert multi["comparisons"]["四轮循环 − 四轮固定"]["all_hit"]["delta"] == -1 / 20
    report = audit.markdown(arms, result)
    assert "| 四轮循环 | multi-0 | multi-0 | multi-0 |" in report
    assert "| 四轮循环 | 100/100 | 12/12 | 12/12 |" in report
