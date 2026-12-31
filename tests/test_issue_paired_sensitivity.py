from fractions import Fraction
from hashlib import sha256

import pytest

from scripts import issue_paired_sensitivity as study


def test_discordance_has_direction_and_exact_conditional_probability():
    table = study.paired_table([(True, True), (True, False), (True, False), (True, False), (False, False)])
    assert table["both"] == 1 and table["neither"] == 1
    assert table["baseline_only"] == 3 and table["treatment_only"] == 0
    assert table["exact_p"] == .25
    for values in ([(False, True), (True, False)], [(False, True)]):
        assert study.paired_table(values)["exact_p"] == 1


def test_zero_discordance_is_distinct_from_perfect_coverage():
    out = study.paired_table([(True, True)] * 2 + [(False, False)] * 8)
    assert out["both"] == 2 and out["neither"] == 8
    assert out["exact_p"] is None
    assert study.zero_upper(10) == pytest.approx(1 - .05 ** .1)


def test_leave_one_out_uses_question_weights_and_lists_all_tied_ids():
    out = study.sensitivity({"first": Fraction(1, 3), "second": Fraction(-1, 3), "third": Fraction(1, 3)})
    assert out["all"] == pytest.approx(1/9)
    assert out["minimum"] == 0 and out["minimum_omitted"] == ["first", "third"]
    assert out["maximum"] == pytest.approx(1/3) and out["maximum_omitted"] == ["second"]


def test_zero_citations_count_as_zero_for_precision():
    assert study.metrics({"gold": 3, "hits": 0, "cited": 0, "tokens": 87}) == {
        "recall": 0, "precision": 0, "tokens": 87}


def test_changed_frozen_input_rejected(tmp_path):
    source = tmp_path / "report.json"
    source.write_text("{}", encoding="utf8")
    assert study.read_frozen(source, sha256(b"{}").hexdigest()) == {}
    with pytest.raises(ValueError, match="指纹"):
        study.read_frozen(source, "0" * 64)


def test_second_write_preserves_existing_report(tmp_path):
    a, b = tmp_path / "a.md", tmp_path / "b.json"
    study.write_exclusive({a: b"alpha", b: b"beta"})
    with pytest.raises(FileExistsError):
        study.write_exclusive({a: b"replacement", b: b"replacement"})
    assert a.read_bytes() == b"alpha" and b.read_bytes() == b"beta"
