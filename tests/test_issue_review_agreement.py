import csv
import io
import json
from hashlib import sha256

import pytest

from scripts import issue_review_agreement as agreement
from scripts import issue_blind_review as review


def test_nominal_kappa_includes_zero_categories_and_undefined():
    result = agreement.dimension(["甲", "乙", "丙"], ["甲", "甲", "甲", "乙"], ["甲", "甲", "乙", "乙"])
    assert result["matched"] == 3
    assert result["agreement"] == .75
    assert result["kappa"] == .5
    assert result["matrix"] == [[2, 1, 0], [0, 1, 0], [0, 0, 0]]
    assert result["counts_a"] == [3, 1, 0] and result["counts_b"] == [2, 2, 0]
    assert agreement.dimension(["甲", "乙"], ["甲"], ["甲"])["kappa"] is None
    assert agreement.dimension(["甲", "乙"], ["甲", "乙"], ["乙", "甲"])["kappa"] == -1


def test_resample_whole_questions_with_turn_weighting():
    # One single-turn question matches, both turns of a second question disagree.
    # Two draws from two clusters can only yield 0, 1/3 or 1 on the first dimension.
    clusters = [(1, (1, 0, 1)), (2, (0, 2, 2))]
    draws = list(agreement.draw_rates(clusters))
    assert len(draws) == agreement.DRAWS == 10000
    assert set(draws) == {(0, 1, 1), (1/3, 2/3, 1), (1, 0, 1)}
    assert draws == list(agreement.draw_rates(clusters))
    assert agreement.bounds(list(range(agreement.DRAWS))) == [249, 9749]


def fixture_tables():
    items = {("internal-key", "hidden-mode", i): ["", "私有提问", "私有答复"] for i in range(1, 5)}
    sheets = review.make_sheets(items)
    raw = []
    for side, sheet in enumerate(sheets):
        rows = review.rows(items, sheet)
        for row in rows[1:]:
            turn = sheet[row[0]][2]
            row[4:] = ["部分" if turn == 1 and side == 0 else "充分", "无法判断" if turn == 2 else "支持",
                       "有" if turn == 3 else "无", "私有理由"]
        raw.append(review.csv_bytes([rows[0], *reversed(rows[1:])]))
    return items, sheets, raw


def test_only_paired_codes_appear_and_all_referral_reasons_survive():
    items, sheets, raw = fixture_tables()
    result = agreement.compare(items, sheets, raw)
    assert result["n"] == 4 and result["clusters"] == 1
    assert result["dimensions"]["争点回应"]["agreement"] == .75
    assert result["dimensions"]["争点回应"]["cluster_interval_95"] == [.75, .75]
    assert result["dimensions"]["引文支持"]["matched"] == 4
    flags = result["review_required"]
    assert len(flags) == 3
    assert {r for f in flags for r in f["reasons"]} == {"争点回应分歧", "引文支持无法判断", "关键错误报告"}
    for f in flags:
        assert sheets[0][f["code_a"]] == sheets[1][f["code_b"]]
    body = json.dumps(result, ensure_ascii=False, allow_nan=False)
    assert all(s not in body for s in ("internal-key", "hidden-mode", "私有"))


@pytest.mark.parametrize("change", ["blank", "invalid", "swapped", "duplicate", "missing", "edited"])
def test_invalid_sheets_cannot_produce_a_result(change):
    items, sheets, raw = fixture_tables()
    rows = list(csv.reader(io.StringIO(raw[0].decode("utf-8-sig"))))
    if change == "swapped":
        raw.reverse()
    else:
        if change == "blank":
            rows[1][7] = " "
        elif change == "invalid":
            rows[1][4] = "不合法"
        elif change == "duplicate":
            rows[1] = rows[2]
        elif change == "missing":
            rows.pop()
        else:
            rows[1][3] += "更改"
        raw[0] = review.csv_bytes(rows)
    with pytest.raises(ValueError):
        agreement.compare(items, sheets, raw)


def test_command_verifies_control_then_emits_only_aggregates(tmp_path, monkeypatch, capsys):
    items, sheets, raw = fixture_tables()
    fingerprint = "synthetic"
    control = json.dumps(dict(report_sha=fingerprint, sheets=sheets), ensure_ascii=False, indent=2).encode()
    monkeypatch.setattr(review, "inventory", lambda: (items, fingerprint))
    monkeypatch.setattr(review, "DEST", tmp_path)
    monkeypatch.setattr(agreement, "CONTROL_SHA", sha256(control).hexdigest())
    file = tmp_path / "仅组织者-对照.json"
    file.write_bytes(control)
    names = [tmp_path / f"test{i}.csv" for i in range(2)]
    for path, payload in zip(names, raw, strict=True):
        path.write_bytes(payload)
    args = ["--compare", *map(str, names)]
    agreement.main(args)
    assert json.loads(capsys.readouterr().out)["n"] == 4
    file.write_bytes(control + b" ")
    with pytest.raises(SystemExit):
        agreement.main(args)
    captured = capsys.readouterr()
    assert not captured.out and "私有" not in captured.err
