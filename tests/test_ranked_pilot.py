import pytest

from scripts.run_ranked_pilot import IDS, plan, route


def test_registered_order_and_only_one_changed_flag():
    jobs = [job for worker in range(1, 5) for job in plan(worker)]
    assert sorted(jobs, key=lambda job: job[0]) == [
        (i, q, mode) for i, q in enumerate(IDS, 1)
        for mode in (("baseline", "ranked") if i % 2 else ("ranked", "baseline"))
    ]
    assert len(jobs) == 20 and len(set(IDS)) == 10
    a, b = route("baseline"), route("ranked")
    assert a["CIVIL_QA_TURN_EVIDENCE"] == b["CIVIL_QA_TURN_EVIDENCE"] == "1"
    assert [k for k in a if a[k] != b[k]] == ["CIVIL_QA_RANKED_BRIEF"]
    assert a["CIVIL_QA_RANKED_BRIEF"] == "0" and b["CIVIL_QA_RANKED_BRIEF"] == "1"
    with pytest.raises(ValueError):
        route("unknown")
    with pytest.raises(ValueError):
        list(plan(0))
