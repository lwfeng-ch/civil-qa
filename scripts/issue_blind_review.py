"""Prepare blinded, independent reviews of the delivered answers from the four-arm trial."""
from __future__ import annotations

import argparse
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
from zipfile import ZIP_DEFLATED, ZipFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.refusal_review import cell, csv_bytes, make_sheets
from scripts.run_issue_ablation import IDS, MODES, ROOT, WORK

DEST = ROOT / "reports/2026-12-31-四组交付盲评"
HEAD = ["盲码", "本题先前问答", "本次提问", "实际答复", "争点回应", "引文支持", "关键错误", "理由和相关原句"]
ALLOWED = ({"充分", "部分", "遗漏", "无法判断"}, {"支持", "部分支持", "错引或漏引", "无需引用", "无法判断"},
           {"有", "无", "无法判断"})
GUIDE = """# 独立评阅说明

每行评阅一次实际交付。先看本次提问及其先前问答，再核对实际答复与适用时点的法条原文。

争点回应可填“充分”“部分”“遗漏”“无法判断”。引文支持可填“支持”“部分支持”“错引或漏引”“无需引用”“无法判断”。
关键错误可填“有”“无”“无法判断”。可能改变结论的主体、事实、适用条件或例外错误属于关键错误。
同一句有多个引文时，请逐条检查是否支持相应主张。保留原数值、单位、比较方向和例外条件后再判断。
请在最后一列记录理由和相关原句，可注明遗漏的必要依据或能够支持该主张的替代依据。
在证据不足时，恰当的澄清或保留也可构成充分回应。逐行独立判断，原始空格表示尚待评阅。
保持前四列与表头原样，完成后以 UTF-8 CSV 另存。请将初评交还组织者。重复问题可能来自不同系统。
"""


def inventory():
    path = ROOT / "reports/2026-12-31-争点双因素消融.json"
    report = path.read_bytes()
    results = json.loads(report)
    if results["errors"] or results["paired"] != len(IDS) or results["eligible"] is None:
        raise ValueError("需先核对完整的正式报告")
    pairs = {p["id"]: p for p in results["pairs"]}
    if set(pairs) != set(IDS) or len(results["pairs"]) != len(IDS):
        raise ValueError("正式报告题号重复或缺失")
    items = {}
    for qid in IDS:
        for mode in MODES:
            raw = (WORK / f"pairs/{qid}-{mode}.json").read_bytes()
            if sha256(raw).hexdigest() != pairs[qid][mode]["sha256"]:
                raise ValueError("逐题记录与已校验的消融报告不符")
            rec = json.loads(raw)
            if (rec["row"]["id"], rec["mode"]) != (qid, mode):
                raise ValueError("分组或题号不符")
            history: list[str] = []
            for i, d in enumerate(rec["row"]["turn_details"], 1):
                items[qid, mode, i] = ["\n\n".join(history), d["question"], d["answer"]]
                history.append(f"前问　{d['question']}\n先前答复　{d['answer']}")
    if len(items) != 48:
        raise ValueError("需要 48 份实际交付")
    return items, sha256(report).hexdigest()


def rows(items, sheet):
    return [HEAD, *[[code, *[cell(v) for v in items[key]], "", "", "", ""] for code, key in sheet.items()]]


def read_labels(raw, items, sheet):
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if next(reader, None) != HEAD:
        raise ValueError("表头有变化")
    expected = {r[0]: r[1:4] for r in rows(items, sheet)[1:]}
    labels = {}
    for r in reader:
        if len(r) != len(HEAD) or expected.pop(r[0], None) != r[1:4]:
            raise ValueError("盲码缺失、重复或交付正文有变化")
        if any(v not in options for v, options in zip(r[4:7], ALLOWED, strict=True)) or not r[7].strip():
            raise ValueError("评阅标签或说明不完整")
        labels[sheet[r[0]]] = r[4:7]
    if expected:
        raise ValueError("缺少评阅行")
    return labels


def packet(path, data, check):
    if check:
        with ZipFile(path) as archive:
            if set(archive.namelist()) != set(data) or any(archive.read(k) != v for k, v in data.items()):
                raise ValueError("评阅包与已冻结材料不符")
    else:
        with ZipFile(path, "x", compression=ZIP_DEFLATED) as archive:
            for k, v in data.items():
                archive.writestr(k, v)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--write", action="store_true")
    action.add_argument("--check", action="store_true")
    action.add_argument("--compare", type=Path, nargs=2, metavar=("甲.csv", "乙.csv"))
    args = parser.parse_args()
    items, fingerprint = inventory()
    sheets = make_sheets(items)
    control = json.dumps(dict(report_sha=fingerprint, sheets=sheets), ensure_ascii=False, indent=2).encode()
    if args.compare:
        if (DEST / "仅组织者-对照.json").read_bytes() != control:
            raise ValueError("请先核对已封存的组织者映射及报告")
        a, b = [read_labels(f.read_bytes(), items, sheet) for f, sheet in zip(args.compare, sheets, strict=True)]
        matched = {title: sum(a[k][i] == b[k][i] for k in a) for i, title in enumerate(HEAD[4:7])}
        review = [k for k in sorted(a) if a[k] != b[k] or "无法判断" in a[k] or a[k][2] == "有"]
        print(json.dumps(dict(n=len(a), matched=matched, review_required=review), ensure_ascii=False, indent=2))
        return
    def check_or_write(folder, check):
        for who, sheet in zip("甲乙", sheets, strict=True):
            packet(folder / f"只发给评阅{who}.zip", {"评阅表.csv": csv_bytes(rows(items, sheet)),
                   "评阅说明.md": GUIDE.encode()}, check)
        path = folder / "仅组织者-对照.json"
        if check:
            if path.read_bytes() != control:
                raise ValueError("组织者映射与逐份记录不符")
        else:
            with path.open("xb") as fp:
                fp.write(control)

    if args.check:
        check_or_write(DEST, True)
    else:
        if DEST.exists():
            raise FileExistsError(DEST)
        with TemporaryDirectory(dir=DEST.parent) as tmp:
            folder = Path(tmp) / "prepared"
            folder.mkdir()
            check_or_write(folder, False)
            check_or_write(folder, True)
            folder.rename(DEST)
    print("双表已核对", len(items), "份逐问交付")


if __name__ == "__main__":
    main()
