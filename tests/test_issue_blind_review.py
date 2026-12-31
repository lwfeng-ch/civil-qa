import pytest

from scripts import issue_blind_review as review


def test_blinding_detects_mixed_submissions_and_incomplete_ratings():
    items = {("demo", "both", 1): ["", "+提问", "答复"], ("demo", "check", 1): ["", "提问", "答复乙"]}
    sheets = review.make_sheets(items)
    table = review.rows(items, sheets[0])
    assert all(len(r) == len(review.HEAD) for r in table)
    assert not any("both" in r or "check" in r for r in table)
    with pytest.raises(ValueError, match="不完整"):
        review.read_labels(review.csv_bytes(table), items, sheets[0])
    for row in table[1:]:
        row[4:] = ["部分", "部分支持", "无", "独立记录"]
    data = review.csv_bytes(table)
    assert len(review.read_labels(data, items, sheets[0])) == 2
    with pytest.raises(ValueError, match="盲码"):
        review.read_labels(data, items, sheets[1])
    table[1][3] += "篡改"
    with pytest.raises(ValueError, match="正文"):
        review.read_labels(review.csv_bytes(table), items, sheets[0])
