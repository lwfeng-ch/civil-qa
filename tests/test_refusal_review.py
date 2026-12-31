"""Synthetic rows only. Real deliverables are exported by the separate CLI."""
import csv
import io
import json

import pytest

from scripts import refusal_review as review


def pairs():
    return {(str(i), mode): (" =123 13900001111", "示例\nqa@example.org") for i in range(3)
            for mode in ("loop", "pipeline")}


def test_independent_blind_sheets_and_exclusive_export(tmp_path):
    sheets = review.make_sheets(pairs())
    assert list(sheets[0].values()) != list(sheets[1].values())
    assert set(sheets[0].values()) == set(sheets[1].values()) == set(pairs())
    assert sheets == review.make_sheets(pairs())
    folder = tmp_path / "export"
    review.export(folder, pairs(), sheets, False)
    review.export(folder, pairs(), sheets, True)
    for path in folder.glob("*.csv"):
        assert path.read_bytes().startswith(b"\xef\xbb\xbf")
        text = path.read_text(encoding="utf-8-sig")
        assert all(s not in text for s in ("loop", "pipeline", "13900001111", "qa@example.org"))
        assert "手机号" in text and "邮箱" in text
        assert all(line[1].startswith("'") and line[-2:] == ["", ""] for line in list(csv.reader(io.StringIO(text)))[1:])
    assert len(list(folder.glob("*.csv"))) == 2
    assert len(json.loads(next(folder.glob("*.json")).read_bytes())["sheets"]) == 2
    with pytest.raises(FileExistsError):
        review.export(folder, pairs(), sheets, False)


@pytest.mark.parametrize("mistake", ["duplicate", "drop", "unknown", "header", "alter", "label", "missing", "extra"])
def test_reject_invalid_rating_files(tmp_path, mistake):
    sheet = review.make_sheets(pairs())[0]
    rows = review.table(pairs(), sheet)
    for row in rows[1:]:
        row[3] = "合适"
    if mistake == "duplicate":
        rows[-1] = rows[1]
    elif mistake == "drop":
        rows.pop()
    elif mistake == "header":
        rows[0][0] = "编号"
    elif mistake == "unknown":
        rows[1][0] = "Z"
    elif mistake == "alter":
        rows[1][2] += "改"
    elif mistake == "label":
        rows[1][3] = "过"
    elif mistake == "missing":
        rows[1][3] = ""
    elif mistake == "extra":
        rows[1].append("")
    path = tmp_path / "review.csv"
    path.write_bytes(review.csv_bytes(rows))
    with pytest.raises(ValueError):
        review.read_labels(path, pairs(), sheet)


def test_pair_by_blind_code_even_after_sorting(tmp_path):
    sheets = review.make_sheets(pairs())
    opinions = []
    for i, sheet in enumerate(sheets):
        rows = review.table(pairs(), sheet)
        for r in rows[1:]:
            r[3] = "合适" if sheet[r[0]][1] == "loop" else "不合适"
        path = tmp_path / f"r{i}.csv"
        path.write_bytes(review.csv_bytes([rows[0]] + rows[:0:-1]))
        opinions.append(review.read_labels(path, pairs(), sheet))
    assert review.agreement(*opinions)["kappa"] == 1.0
    opinions[0]["1", "loop"] = "不合适"
    result = review.agreement(*opinions)
    assert result["observed"] == 5/6 and result["kappa"] == pytest.approx(2/3)
    assert len(result["disagreements"]) == 1
    assert result["review_required"] == [dict(id="1", mode="loop")]


def test_undefined_kappa_and_no_unpaired_subsets():
    votes = dict.fromkeys(pairs(), "无法判断")
    assert review.agreement(votes, votes)["kappa"] is None
    assert len(review.agreement(votes, votes)["review_required"]) == len(votes)
    with pytest.raises(ValueError):
        review.agreement(votes, {})
    with pytest.raises(ValueError):
        review.agreement({}, {})
