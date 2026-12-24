import csv
import io
import json
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parents[1] / "data" / "eval"
CSV = (ROOT / "case_testset_v1.csv").read_bytes()


def test_case_csv_xlsx_roundtrip():
    from app import eval_import as datasets

    rows = list(csv.reader(io.StringIO(CSV.decode("utf-8-sig"))))
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    expected = [json.loads(line) for line in (ROOT / "case_testset_v1.jsonl").read_text(encoding="utf-8").splitlines()]
    for name, data in [("case.csv", CSV), ("case.xlsx", out.getvalue())]:
        items = datasets.parse(name, data)
        assert len(items) == 100
        for item, original in zip(items, expected):
            for key in ("id", "category", "level", "gold_articles", "answerable", "turns", "key_points", "must_not"):
                assert item.get(key) == original.get(key), (item["id"], key)
        assert items[56]["turns"][0] == items[56]["question"]
        assert not items[76]["answerable"]


@pytest.mark.parametrize("suffix", ["csv", "xlsx"])
@pytest.mark.parametrize("empty", [False, True])
def test_numbered_parts_preserve_decimals_and_reject_empty_entries(suffix, empty):
    from app.eval_import import parse
    from app.eval_store import Problem

    header, first, second = list(csv.reader(io.StringIO(CSV.decode("utf-8-sig"))))[:3]
    second[6] = "1. 仅有一项\n2．" if empty else "0.5 年\n2. 1.25 倍"
    second[8] = "1、" if empty else "3．14%\n2、20%"
    second[9] = "1.5 倍"
    rows = [header, first, second]
    if suffix == "csv":
        buf = io.StringIO()
        csv.writer(buf).writerows(rows)
        data = buf.getvalue().encode()
    else:
        book = openpyxl.Workbook()
        for row in rows:
            book.active.append(row)
        out = io.BytesIO()
        book.save(out)
        data = out.getvalue()
    if empty:
        with pytest.raises(Problem) as exc:
            parse("case." + suffix, data)
        assert {(e["row"], e["column"]) for e in exc.value.detail["errors"]} == {(3, "标准回答"), (3, "必含要点")}
    else:
        item = parse("case." + suffix, data)[1]
        assert item["conclusion"] == "0.5 年"
        assert item["standard_answer"] == ["0.5 年", "1.25 倍"]
        assert item["key_points"] == ["3．14%", "20%"]
        assert item["must_not"] == ["1.5 倍"]


def test_import_rejects_entire_file():
    from app import eval_import as datasets
    from app.eval_store import Problem

    bad = CSV.replace(b"T02,", b"T01,").replace("《民法典》#第19条".encode(), b"bad")
    with pytest.raises(Problem) as exc:
        datasets.parse("bad.csv", bad)
    assert {"题号", "标准条号"} <= {e["column"] for e in exc.value.detail["errors"]}
    assert all(e["row"] >= 2 and e["reason"] for e in exc.value.detail["errors"])
    for name, data, status in [
        ("x.xls", CSV, 415),
        ("bad.xlsx", b"broken", 400),
        ("x.csv", b"X" * (5 * 1024**2 + 1), 413),
        ("x.csv", b"", 400),
        ("x.csv", CSV.replace("第2轮：".encode(), "第3轮：".encode()), 400),
    ]:
        with pytest.raises(Problem) as exc:
            datasets.parse(name, data)
        assert exc.value.status == status
    lines = list(csv.reader(io.StringIO(CSV.decode("utf-8-sig"))))
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(lines[0])
    for i in range(500):
        writer.writerow([str(i), *lines[1][1:]])
    assert len(datasets.parse("ok.csv", buf.getvalue().encode())) == 500
    writer.writerow(["501", *lines[1][1:]])
    with pytest.raises(Problem) as exc:
        datasets.parse("big.csv", buf.getvalue().encode())
    assert exc.value.status == 413


def test_preview_revalidate_remove_preserves_run(monkeypatch, tmp_path):
    from app import eval_import as datasets
    from app.eval_store import Problem, Store

    preview = datasets.preview(1, "a.csv", CSV)
    assert preview["count"] == 100 and len(preview["preview"]) == 5
    for user, data in [(2, CSV), (1, CSV + b"\n")]:
        with pytest.raises(Problem) as exc:
            datasets.confirm(user, "a.csv", data, preview["preview_token"])
        assert exc.value.status == 409
    store = Store(tmp_path / "eval.db")
    try:
        items = datasets.confirm(1, "a.csv", CSV, preview["preview_token"])
        with monkeypatch.context() as patch:
            patch.setattr("app.eval_store.os.replace", lambda *_: (_ for _ in ()).throw(OSError()))
            with pytest.raises(OSError):
                store.create_set(1, "a.csv", items)
        assert len(store.sets(1)) == 1
        item = store.create_set(1, "a.csv", items)
        assert len(store.sets(1)) == 2 and len(store.sets(2)) == 1
        assert len(list(tmp_path.rglob("*.jsonl"))) == 1
        with pytest.raises(Problem):
            store.remove(1, "builtin")
        store.remove(1, item["id"])
        assert len(store.sets(1)) == 1
    finally:
        store.close()
