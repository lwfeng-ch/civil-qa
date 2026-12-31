"""Build offline reviewers from the two sealed, blank CSVs. No customer data or server required."""
from __future__ import annotations

import argparse
from base64 import b64encode
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.issue_blind_review import ALLOWED, DEST, HEAD

SOURCE = Path(__file__).with_name("issue_review_ui")
TARGET = DEST.parent / "2026-12-31-逐问离线评阅"
PACKETS = {
    "甲": ("A", "c4f6834cd5a2279f098a1b95efbdf1288b1260185ed585788947483e74eb7ef4"),
    "乙": ("B", "d0e9ce33a88d1be2d0562e574c5297a2905a3f58ec83e79e5d1b5067a06979a1"),
}
CHOICES = [["充分", "部分", "遗漏", "无法判断"], ["支持", "部分支持", "错引或漏引", "无需引用", "无法判断"],
           ["有", "无", "无法判断"]]


def sheet(path: Path, prefix: str, digest: str) -> bytes:
    with ZipFile(path) as z:
        if z.namelist().count("评阅表.csv") != 1 or z.getinfo("评阅表.csv").file_size > 1_000_000:
            raise ValueError("表格来源异常")
        raw = z.read("评阅表.csv")
    if sha256(raw).hexdigest() != digest:
        raise ValueError("空白表与来源指纹不符")
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if next(reader, None) != HEAD or tuple(map(set, CHOICES)) != ALLOWED:
        raise ValueError("评阅表协议发生变化")
    data: list[list[str]] = []
    for row in reader:
        if len(row) != len(HEAD) or row[0] != f"{prefix}{len(data)+1:03}" or any(row[4:]):
            raise ValueError("盲码异常或表格已有评阅意见")
        data.append(row[:4])
    if len(data) != 48:
        raise ValueError("评阅材料数量不符")
    payload = json.dumps(dict(data=data, columns=HEAD, choices=CHOICES), ensure_ascii=False).replace("<", r"\u003c")
    js = (SOURCE / "review.js").read_text(encoding="utf-8")
    parts = {"css": (SOURCE / "review.css").read_text(encoding="utf-8"),
             "js": js, "hash": b64encode(sha256(js.encode()).digest()).decode(), "payload": payload}
    template = (SOURCE / "review.html").read_text(encoding="utf-8")
    # Single substitution pass prevents source text from acting as template syntax.
    return re.sub(r"@@(\w+)@@", lambda m: parts[m[1]], template).encode()


def render_all() -> dict[str, bytes]:
    return {f"评阅{name}.html": sheet(DEST / f"只发给评阅{name}.zip", prefix, digest)
            for name, (prefix, digest) in PACKETS.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()
    pages = render_all()
    if args.write:
        if TARGET.exists():
            raise FileExistsError(TARGET)
        with TemporaryDirectory(dir=TARGET.parent) as tmp:
            folder = Path(tmp) / "prepared"
            folder.mkdir()
            for name, content in pages.items():
                with (folder / name).open("xb") as output:
                    output.write(content)
            folder.rename(TARGET)
    if args.check or args.write:
        if {p.name for p in TARGET.iterdir()} != set(pages):
            raise ValueError("请核查已生成目录，评分另存到其他位置")
        for name, content in pages.items():
            if (TARGET / name).read_bytes() != content:
                raise ValueError(f"{name} 与封存输入不一致")
    print("评阅页面已核对" if args.check or args.write else "生成预检通过", "共两份，每份 48 问")


if __name__ == "__main__":
    main()
