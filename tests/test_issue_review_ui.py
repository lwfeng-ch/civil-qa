from hashlib import sha256
import json
import re
from zipfile import ZipFile

import pytest

from scripts import build_issue_review_ui as ui
from scripts.issue_blind_review import HEAD
from scripts.refusal_review import csv_bytes


def packed(tmp_path, rows):
    content = csv_bytes(rows)
    source = tmp_path / "example.zip"
    with ZipFile(source, "w") as f:
        f.writestr("评阅表.csv", content)
    return source, sha256(content).hexdigest()


def records():
    return [HEAD, *[[f"A{n:03}", "", '甲问，“报价”\n下一行', "</script><script>alert(1)</script>", "", "", "", ""]
                    for n in range(1, 49)]]


def test_locked_source_and_inert_payload(tmp_path):
    path, digest = packed(tmp_path, records())
    with pytest.raises(ValueError):
        ui.sheet(path, "A", "wrong")
    with pytest.raises(ValueError):
        ui.sheet(path, "B", digest)
    page = ui.sheet(path, "A", digest).decode()
    assert "</script><script>alert" not in page
    assert "default-src 'none'" in page and "connect-src 'none'" in page
    raw = re.search('<script id="payload" type="application/json">(.*?)</script>', page)
    assert raw and json.loads(raw.group(1))["data"] == [r[:4] for r in records()[1:]]


@pytest.mark.parametrize("col", [0, 4, 5, 6, 7])
def test_rejects_duplicates_and_preexisting_labels(tmp_path, col):
    rows = records()
    rows[1][col] = "A002"
    path, digest = packed(tmp_path, rows)
    with pytest.raises(ValueError):
        ui.sheet(path, "A", digest)
