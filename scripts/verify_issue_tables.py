"""仅用 Python 标准库从四份冻结 JSON 复算论文表格与按题分解。"""
from __future__ import annotations

from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
from typing import TypedDict


REPORTS = Path(__file__).resolve().parent.parent / "reports"
HASHES = {
    "争点双因素消融": "731fe5e0b93a050f72b4cdaf0c18666dd1848028340c1d95f1339521adf72d81",
    "争点交付轨迹": "a82165fbafc621d456503e4f455f34e2efa22d772c97ad4e415eef8b2a1c85cf",
    "段内引文回放": "70cb6be99daab70d6f66f0d5d856f5007c8891b55ed07bc679854d2d918f0493",
    "并引连续汉字勘误": "30450e64c5f417c6a1e29b97931cefe288f9e7b9cb199a58ed03a19fcc045fd6",
}
GROUPS = {(True, True): "两组均通过", (True, False): "仅原流程通过",
          (False, True): "仅两项同开通过", (False, False): "两组均未整题通过"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def load(name):
    raw = (REPORTS / f"2026-12-31-{name}.json").read_bytes()
    require(sha256(raw).hexdigest() == HASHES[name], f"{name} 指纹不符")
    return json.loads(raw)


def ratio(row, key):
    return Fraction(row["hits"], row[key] or 1)


class Contribution(TypedDict):
    ids: list[str]
    hits: int
    recall: Fraction
    precision: Fraction


def decompose(pairs) -> dict[str, Contribution]:
    """每组的分母都是全样本题数，贡献以百分点计。"""
    groups = {name: Contribution(ids=[], hits=0, recall=Fraction(), precision=Fraction()) for name in GROUPS.values()}
    for case in pairs:
        a, b = case["baseline"], case["both"]
        group = groups[GROUPS[a["passed"], b["passed"]]]
        group["ids"].append(case["id"])
        group["hits"] += b["hits"] - a["hits"]
        group["recall"] += 100 * (ratio(b, "gold") - ratio(a, "gold")) / len(pairs)
        group["precision"] += 100 * (ratio(b, "cited") - ratio(a, "cited")) / len(pairs)
    return groups


def trial(report, trace, replay):
    pairs = report["pairs"]
    ids = {p["id"] for p in pairs}
    require(not report["errors"] and len(pairs) == len(ids) == 10, "配对不完整")
    require(ids == trace["cases"].keys() == replay["cases"].keys(), "题目不一致")
    print("组别  主指标  整题通过  通过问数  宏召回  宏精确  命中组合  观测token")
    flags = linked = gaps = cancelled = 0
    for mode in ("baseline", "guide", "check", "both"):
        rows = [case[mode] for case in pairs]
        expected = report["observed"][mode]
        for case, row in zip(pairs, rows):
            key = case["id"]
            evidence = trace["cases"][key][mode]
            review = replay["cases"][key][mode]
            require(row["sha256"] == review["row_sha"], "原始记录不一致")
            require(row["hits"] == len(evidence["hits"]["cited"]) and row["gold"] == evidence["gold"], "命中不符")
            require(row["statuses"] == [t["status"] for t in review["turns"]], "回放终态不符")
            require(row["passed"] == all(s == "passed" for s in row["statuses"]), "通过口径不符")
            require(row["primary"] == (row["passed"] and row["hits"] == row["gold"]), "主指标不符")
            for turn in review["turns"]:
                for event in turn["reviews"]:
                    require(not event["unresolved"] and event["flags"] == len(event["linked"])+len(event["kept"]),
                            "回放记录未对齐")
                    flags += event["flags"]
                    linked += len(event["linked"])
                    gaps += int(event["gap"])
                    # After submission one, a topical hint was recorded but could not itself reject a draft.
                    has_blocker = any(f["reason"] != "unaddressed" or event["attempt"] == 1 for f in event["kept"])
                    all_linked = bool(event["gap"] and event["linked"] and not has_blocker)
                    require(event["all_triggers_linked"] == all_linked, "原打回和可关联项不符")
                    cancelled += int(all_linked)
        totals = {k: sum(r[k] for r in rows) for k in ("primary", "passed", "tokens")}
        totals["turns_passed"] = sum(r["statuses"].count("passed") for r in rows)
        totals["turns"] = sum(len(r["statuses"]) for r in rows)
        for k, d in (("recall", "gold"), ("precision", "cited")):
            totals[k] = round(float(sum(ratio(r, d) for r in rows) / len(rows)), 6)
        require(all(expected[k] == v for k, v in totals.items()), "四组表格不符")
        hits = sum(r["hits"] for r in rows)
        print(mode, totals["primary"], totals["passed"], f"{totals['turns_passed']}/{totals['turns']}",
              f"{totals['recall']:.2%}", f"{totals['precision']:.2%}", hits, totals["tokens"])
    require((linked, flags, cancelled, gaps) == (45, 51, 19, 25), "回放汇总不符")
    print(f"段内关联 {linked}/{flags}，全部触发项均可关联的打回 {cancelled}/{gaps}")
    groups = decompose(pairs)
    require([len(g["ids"]) for g in groups.values()] == [6, 3, 0, 1], "分组不符")
    for name, g in groups.items():
        print(name, "、".join(g["ids"]) or "无", f"命中净变 {g['hits']:+d}",
              f"召回贡献 {float(g['recall']):+.2f}，精确贡献 {float(g['precision']):+.2f} 个百分点")
    for metric, delta in (("recall", sum(g["recall"] for g in groups.values())),
                          ("precision", sum(g["precision"] for g in groups.values()))):
        require(round(float(delta / 100), 9) == report["contrasts"]["both-baseline"][metric], "差值不符")
        print(metric, f"{float(delta):+.2f} 个百分点")
    lost: set[tuple[str, str]] = set()
    for key in groups["仅原流程通过"]["ids"]:
        details = trace["cases"][key]
        before = set(details["baseline"]["hits"]["cited"])
        after = details["both"]["hits"]
        require(not after["cited"] and before <= set(after["kept"]), "净损失归属不符")
        lost.update((key, ref) for ref in before)
    require(len(lost) == -sum(g["hits"] for g in groups.values()) == 7, "净损失数不符")
    print("仅原流程通过的三题中，7 个损失组合均已保留。此为事后分解。")


def mixed_probes(report):
    data = report["controlled"]
    probes = [c for c in data["cases"] if c["name"] == "并引干扰"]
    matches = sum(c["observed"]["rejected"] == c["expected_review"] for c in data["cases"])
    detected = sum("mixed_weak" in c["observed"]["reasons"] and c["observed"]["rejected"] for c in probes)
    clean = sum(not c["observed"]["rejected"] for c in data["control_cases"])
    require((matches, len(data["cases"]), detected, len(probes), clean, len(data["control_cases"])) ==
            (100, 102, 15, 17, 17, 17), "受控编辑复算不符")
    print(f"受控编辑符合预期 {matches}/102，并引干扰检出 {detected}/17，双来源控制放行 {clean}/17")


def main():
    report, trace, replay, mixed = (load(name) for name in HASHES)
    require(trace["report_sha"] == replay["report_sha"] ==
            mixed["inputs"]["reports/2026-12-31-争点双因素消融.json"] == HASHES["争点双因素消融"],
            "各表未绑定同一主报告")
    trial(report, trace, replay)
    mixed_probes(mixed)
    print("四份冻结报告指纹与各表复算一致。")


if __name__ == "__main__":
    main()
