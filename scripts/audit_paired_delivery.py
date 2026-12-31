"""离线复算第二、四轮问答交付与题级引用。仅创建新报告，--check 逐字节核对已有报告。"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import Counter
from math import comb
from pathlib import Path
from statistics import quantiles

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "论文/写作准备/复核证据"
REPORT = ROOT / "reports/2026-12-31-多轮完整交付"
SOURCES = {
    "优化后双模式": "3b023478b30ecd26317a995cc262cdc50a050adc284954eac7fd69a106be01c4",
    "第四轮100对": "5bf143bfdab4a1a49277e7f253df42b0d6d4f46b68840b100b125c873757e69c",
}
SEED, DRAWS = 20261231, 10_000
MODES = {"loop": "循环", "pipeline": "固定"}
METRICS = {
    "last": "末问通过", "hit": "任一命中", "cover": "完整覆盖", "all": "每问通过",
    "all_hit": "每问通过且命中", "all_cover": "每问通过且完整覆盖",
}


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def load(path: Path, expected: str) -> dict:
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == expected, f"{path} 的 SHA-256 不符")
    return json.loads(data)


def score(entry: dict) -> dict:
    row, turns = entry["row"], entry["turns"]
    qid = row["id"]
    require(len(turns) == (2 if row["category"] == "multi" else 1), f"{qid} 问数不符")
    statuses = [t["status"] for t in turns]
    require(set(statuses) <= {"passed", "blocked", "degraded", "give_up", "error"}, f"{qid} 未知状态")
    require(statuses[-1] == row["status"], f"{qid} 末问状态不符")
    require(all(isinstance(x, list) and all(isinstance(v, str) and v for v in x)
                for x in [row["gold"], row["citations"], *(t["cited"] for t in turns)]), f"{qid} 引用格式异常")
    refs = {c for t in turns for c in t["cited"]}
    require(refs == set(row["citations"]), f"{qid} 累计引用与逐问并集不符")
    gold = set(row["gold"])
    require(row["answerable"] is bool(gold) and bool(gold) == (row["category"] != "refuse"), f"{qid} 参考与可答标记不符")
    hit, cover = bool(gold & refs), bool(gold) and gold <= refs
    passed = all(s == "passed" for s in statuses)
    return {
        "category": row["category"], "statuses": statuses, "refusal_ok": row["refusal_ok"],
        "last": statuses[-1] == "passed", "hit": hit, "cover": cover, "all": passed,
        "all_hit": passed and hit, "all_cover": passed and cover,
    }


def align(second: dict, fourth: dict) -> dict:
    """Use an identical question order in all arms, even if records were interleaved."""
    order = second["settings"]["ids"]
    positions = {qid: i for i, qid in enumerate(order, 1)}
    require(len(positions) == len(order) > 0, "题单为空或重复")
    for key in ("ids", "model", "data_sha", "judge_sha"):
        require(second["settings"][key] == fourth["settings"][key], f"{key} 变化")
    truth, arms = {}, {}
    for label, batch in (("二轮", second), ("四轮", fourth)):
        require(batch["n"] == len(order), f"{label} 计划题数不符")
        index = {mode: {} for mode in MODES}
        for entry in batch["records"]:
            mode, row = entry["mode"], entry["row"]
            qid = row["id"]
            require(qid in positions and positions[qid] == entry["position"], f"{label} {qid} 题序不符")
            require(mode in index and qid not in index[mode], f"{label} {qid} 模式无效或重复")
            index[mode][qid] = score(entry)
            signature = row["question"], row["category"], set(row["gold"])
            require(truth.setdefault(qid, signature) == signature, f"{label} {qid} 问题、分层或参考不符")
        for mode, name in MODES.items():
            require(index[mode].keys() == positions.keys(), f"{label}{name} 缺题")
            arms[label + name] = {qid: index[mode][qid] for qid in order}
    return arms


def paired(diffs: list[int]) -> dict:
    """Each difference represents one question, including all its turns in both arms."""
    n = len(diffs)
    x, y = diffs.count(1), diffs.count(-1)
    require(n > 0 and x + y + diffs.count(0) == n, "需要非空配对二元差值")
    k = x + y
    p = min(1.0, 2 * sum(comb(k, i) for i in range(min(x, y) + 1)) / 2**k)
    # Reset for each metric to resample the same paired question positions in a stratum.
    rng = random.Random(SEED)
    samples = [sum(rng.choices(diffs, k=n)) / n for _ in range(DRAWS)]
    cuts = quantiles(samples, n=40, method="inclusive")
    return dict(n=n, left_only=x, right_only=y, delta=(x - y) / n, p=p, low=cuts[0], high=cuts[-1])


def summarize(arms: dict) -> dict:
    reference = arms["四轮循环"]
    counts = Counter(row["category"] for row in reference.values())
    require(counts == dict(single=48, multi=20, cross=8, adversarial=12, refuse=12), "题集分层变化")
    result = {}
    for cohort, ids in {
        "有参考题": [q for q, row in reference.items() if row["category"] != "refuse"],
        "其中多轮题": [q for q, row in reference.items() if row["category"] == "multi"],
    }.items():
        totals = {name: {k: sum(rows[q][k] for q in ids) for k in METRICS} for name, rows in arms.items()}
        comparisons = {}
        for left, right in (("四轮循环", "四轮固定"), ("四轮循环", "二轮循环"), ("四轮固定", "二轮固定")):
            comparisons[f"{left} − {right}"] = {
                k: paired([arms[left][q][k] - arms[right][q][k] for q in ids]) for k in METRICS
            }
        result[cohort] = dict(n=len(ids), counts=totals, comparisons=comparisons)
    return result


def markdown(arms: dict, summary: dict) -> str:
    gold, multi = summary["有参考题"], summary["其中多轮题"]
    loop, fixed = multi["counts"]["四轮循环"], multi["counts"]["四轮固定"]
    lines = [
        "# 同题复核 · 多轮问答的交付和引用", "",
        f"第四轮有参考的 {gold['n']} 题中，每问通过且命中至少一条参考的有"
        f"循环组 {gold['counts']['四轮循环']['all_hit']} 题、固定组 {gold['counts']['四轮固定']['all_hit']} 题。"
        f"单看其中 {multi['n']} 道多轮题，按累计引用命中计，两组分别为 {loop['hit']} 和 {fixed['hit']} 题。"
        f"同时要求每问通过后，分别为 {loop['all_hit']} 和 {fixed['all_hit']} 题。", "",
        "依据[补充统计方案](../docs/preregister/2026-12-31-多轮完整交付补充.md)，"
        "复核两次开发实验。原始归档未改动，未调用检索或模型。"
        "同一题的两次提问只计一题。每问均须为 passed 才算每问通过。"
        "命中与完整覆盖分别检查整题引用并集与参考集合有交集、包含全部参考。"
        "没有逐问参考，无法判定每问是否引对，也无法据此判断法律结论正确。", "",
        "下表以题为单位。差值为左组减右组，按百分点列示。"
        "不一致对数按仅左组满足 / 仅右组满足排列。"
        f"95% 区间采用按题配对、有放回的百分位自助法，种子 {SEED}，重复 {DRAWS} 次，"
        "取 2.5% 和 97.5% 分位数。p 值取双侧精确 McNemar 检验，未校正多重比较。"
        "小样本时自助法区间可能与精确检验给出不同信号，两组完全一致时区间退化。"
        "所有比较均为探索性，跨轮变化仅作开发对照。", "",
    ]
    for cohort, part in summary.items():
        n = part["n"]
        lines.extend([
            f"## {cohort}（{n} 题）", "",
            "| 组别 | " + " | ".join(METRICS.values()) + " |", "|---|" + "---:|" * len(METRICS),
        ])
        for name, counts in part["counts"].items():
            lines.append(f"| {name} | " + " | ".join(f"{counts[k]}/{n}" for k in METRICS) + " |")
        for comparison, metrics in part["comparisons"].items():
            lines.extend(["", f"### {comparison}", "",
                          "| 指标 | 不一致对数 | 差值 | 95% 区间 | p |", "|---|---:|---:|---:|---:|"])
            for k, m in metrics.items():
                lines.append(
                    f"| {METRICS[k]} | {m['left_only']} / {m['right_only']} | {m['delta'] * 100:+.2f} | "
                    f"[{m['low'] * 100:+.2f}, {m['high'] * 100:+.2f}] | {m['p']:.5g} |"
                )
        lines.append("")
    lines.extend([
        "## 末问通过或累计命中，但未能每问通过的题号", "",
        "| 组别 | 末问通过 | 累计命中 | 累计完整覆盖 |", "|---|---|---|---|",
    ])
    for name, rows in arms.items():
        missed = [q for q, row in rows.items() if row["category"] != "refuse" and not row["all"]]
        ids = ["、".join(q for q in missed if rows[q][key]) or "无" for key in ("last", "hit", "cover")]
        lines.append(f"| {name} | " + " | ".join(ids) + " |")
    lines.extend([
        "", "## 全样本与无参考拒答题", "",
        "全体末问通过仅反映系统状态。拒答待核计为未知，保留其他自动判定，全部拒答题均排除在上方引用分母外。", "",
        "| 组别 | 全体末问通过 | 拒答题末问通过 | 拒答待人工复核 | 待核题号 |", "|---|---:|---:|---:|---|",
    ])
    for name, rows in arms.items():
        refusals = [q for q, row in rows.items() if row["category"] == "refuse"]
        pending = [q for q in refusals if rows[q]["refusal_ok"] is None]
        lines.append(
            f"| {name} | {sum(r['last'] for r in rows.values())}/{len(rows)} | "
            f"{sum(rows[q]['last'] for q in refusals)}/{len(refusals)} | {len(pending)}/{len(refusals)} | "
            f"{'、'.join(pending) or '无'} |"
        )
    lines.extend(["", "## 离线复算", "", "输入为下列归档的逐题结果。SHA-256 及逐题状态见"
                  f"[同名 JSON]({REPORT.name}.json)，不含回答正文。", ""])
    lines.extend(f"- `论文/写作准备/复核证据/{name}/逐题结果.json`" for name in SOURCES)
    lines.extend(["", "在仓库根目录运行以下命令。首次生成报告时省略 `--check`，已存在的不同内容不会被覆盖。", "",
                  "```powershell", r".\.venv\Scripts\python.exe scripts\audit_paired_delivery.py --check", "```", ""])
    return "\n".join(lines)


def save(path: Path, content: str, check: bool) -> None:
    data = content.encode("utf-8")
    if path.exists() or check:
        require(path.is_file() and path.read_bytes() == data, f"{path} 缺失或与复算不符")
    else:
        with path.open("xb") as file:
            file.write(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只检查既有报告，不写入文件")
    args = parser.parse_args()
    arms = align(*(load(ARCHIVE / name / "逐题结果.json", sha) for name, sha in SOURCES.items()))
    summary = summarize(arms)
    report = dict(sha256=SOURCES, seed=SEED, draws=DRAWS, metrics=METRICS, summary=summary, arms=arms)
    save(REPORT.with_suffix(".json"), json.dumps(report, ensure_ascii=False, indent=2) + "\n", args.check)
    save(REPORT.with_suffix(".md"), markdown(arms, summary), args.check)
    print("逐字节复算一致" if args.check else "报告已生成或一致", REPORT)


if __name__ == "__main__":
    main()
