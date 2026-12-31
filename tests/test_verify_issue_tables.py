from fractions import Fraction

import pytest

from scripts import verify_issue_tables as audit


def test_all_pairs_remain_in_denominator_including_empty_citations():
    good = dict(passed=True, hits=1, gold=3, cited=2)
    empty = dict(passed=False, hits=0, gold=3, cited=0)
    pairs = [dict(id="A", baseline=good, both=empty), dict(id="B", baseline=good, both=good)]
    row = audit.decompose(pairs)["仅原流程通过"]
    assert row == dict(ids=["A"], hits=-1, recall=Fraction(-50, 3), precision=-25)


def test_rejects_changed_summary_before_parsing(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "REPORTS", tmp_path)
    (tmp_path / "2026-12-31-争点双因素消融.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="指纹"):
        audit.load("争点双因素消融")
