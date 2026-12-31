from types import SimpleNamespace
import pytest

from scripts import run_nim_delivery as d


def test_registered_two_arm_order_and_switches():
    work = [unit for lane in range(1, 5) for unit in d.plan(lane)]
    assert len(work) == 20 and len(set(work)) == 20
    for i, qid in enumerate(d.IDS, 1):
        expected = ["baseline", "revised"] if i % 2 else ["revised", "baseline"]
        assert [m for p, q, m in work if p == i and q == qid] == expected
    a, b = (d.route(m) for m in d.MODES)
    assert a["CIVIL_QA_ISSUE_GUIDE"] == b["CIVIL_QA_ISSUE_GUIDE"] == "0"
    assert {key for key in a if a[key] != b[key]} == {
        "CIVIL_QA_ISSUE_CHECK", "CIVIL_QA_ISSUE_PARAGRAPH", "CIVIL_QA_ISSUE_MIXED"}
    with pytest.raises(RuntimeError):
        d.route("both")


def test_model_change_or_payment_required_stops_workers(monkeypatch, tmp_path):
    monkeypatch.setattr(d, "WORK", tmp_path)
    monkeypatch.setattr(d.runner, "WORK", tmp_path)
    d.after(1, SimpleNamespace(status_code=402))
    assert (tmp_path / "pause").is_file()
    other = tmp_path / "different"
    other.mkdir()
    monkeypatch.setattr(d, "WORK", other)
    monkeypatch.setattr(d.runner, "WORK", other)
    with pytest.raises(RuntimeError, match="model changed"):
        d.before(SimpleNamespace(content=b'{"model":"other"}', method="POST",
                                 url=d.runner.ENDPOINT + "/chat/completions"))
    assert (other / "pause").is_file()
