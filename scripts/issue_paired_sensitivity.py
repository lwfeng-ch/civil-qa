"""Offline question-paired sensitivity analysis of the frozen ten-question study."""
from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
from math import comb, expm1, log
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "reports/2026-12-31-争点双因素消融.json"
FINGERPRINT = "731fe5e0b93a050f72b4cdaf0c18666dd1848028340c1d95f1339521adf72d81"
BASE = ROOT / "reports/2026-12-31-争点配对稳健性"
ARMS = {"both": "两项同开", "guide": "仅争点提示"}
ENDS = {"primary": "每问通过且累计完整覆盖", "passed": "每问均通过"}
IDS = "T58 T92 T01 T91 T65 T53 T43 T29 T18 T47".split()


def read_frozen(path, digest):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("输入报告指纹异常")
    return json.loads(raw)


def paired_table(values):
    counts = Counter(values)
    left = counts[True, False]
    right = counts[False, True]
    discordant = left + right
    p = None
    if discordant:
        tail = sum(comb(discordant, i) for i in range(min(left, right) + 1))
        p = float(min(Fraction(1), Fraction(2 * tail, 2 ** discordant)))
    return dict(both=counts[True, True], baseline_only=left, treatment_only=right,
                neither=counts[False, False], discordant=discordant, exact_p=p)


def zero_upper(n, alpha=.05):
    """One-sided binomial upper limit when every independent pair was concordant."""
    return -expm1(log(alpha) / n)


def metrics(arm):
    hits, gold, cited, tokens = (arm[k] for k in ("hits", "gold", "cited", "tokens"))
    if gold <= 0 or not 0 <= hits <= min(gold, cited) or tokens < 0:
        raise ValueError("逐题指标超出定义范围")
    return dict(recall=Fraction(hits, gold), precision=Fraction(hits, cited or 1), tokens=Fraction(tokens))


def sensitivity(diffs):
    n = len(diffs)
    if n < 2:
        raise ValueError("留一题需至少两题")
    total = sum(diffs.values(), Fraction(0))
    reduced = {k: (total - v) / (n - 1) for k, v in diffs.items()}
    lo, hi = min(reduced.values()), max(reduced.values())
    return dict(all=float(total / n), minimum=float(lo), maximum=float(hi),
                minimum_omitted=[k for k, v in reduced.items() if v == lo],
                maximum_omitted=[k for k, v in reduced.items() if v == hi],
                by_omitted={k: float(v) for k, v in reduced.items()})


def analyze(r):
    if r["errors"] or r["paired"] != len(IDS) or [p["id"] for p in r["pairs"]] != IDS:
        raise ValueError("报告样本、顺序或完整性异常")
    output = {}
    for name in ARMS:
        tables = {key: paired_table([(p["baseline"][key], p[name][key]) for p in r["pairs"]]) for key in ENDS}
        diffs = {}
        for p in r["pairs"]:
            before, after = metrics(p["baseline"]), metrics(p[name])
            diffs[p["id"]] = {k: after[k] - before[k] for k in before}
        estimates = {k: sensitivity({qid: row[k] for qid, row in diffs.items()})
                     for k in ("recall", "precision", "tokens")}
        out = dict(tables=tables, estimates=estimates,
                   both_primary_ids=[p["id"] for p in r["pairs"] if p[name]["primary"] and p["baseline"]["primary"]])
        if not tables["primary"]["discordant"]:
            out["discordance_upper_95_iid"] = zero_upper(len(IDS))
        output[name] = out
    return dict(source_sha256=FINGERPRINT, n=len(IDS), comparisons=output)


def markdown(result):
    lines = ["# 十题四组试验的配对稳健性", "",
             "这项事后分析使用十道开发题。每道题在四个条件下均从头作答，多问按题合并，十题等权。"
             "主指标要求整题每问通过程序验收且累计覆盖全部参考。", ""]
    for arm, title in ARMS.items():
        comp = result["comparisons"][arm]
        lines += [f"## {title}与原流程", "",
                  "|终点|两组达标|仅处理达标|仅原流程达标|两组均未达标|精确 McNemar 双侧 p|",
                  "|---|---:|---:|---:|---:|---:|"]
        for key, end in ENDS.items():
            t = comp["tables"][key]
            prob = "无不一致对" if t["exact_p"] is None else f"{t['exact_p']:.4g}"
            lines.append(f"|{end}|{t['both']}|{t['treatment_only']}|{t['baseline_only']}|{t['neither']}|{prob}|")
        lines += ["", "两组同时达到主指标的题号为 " + "、".join(comp["both_primary_ids"]) + "。", "",
                  "|指标（处理减原流程）|十题平均差|留一题后的最小差|移除题号|留一题后的最大差|移除题号|",
                  "|---|---:|---:|---|---:|---|"]
        for k, label in (("recall", "宏召回（百分点）"), ("precision", "宏精确（百分点）"),
                         ("tokens", "平均观测 token / 题")):
            d = comp["estimates"][k]
            scale = 1 if k == "tokens" else 100
            lines.append(f"|{label}|{scale*d['all']:+.2f}|{scale*d['minimum']:+.2f}|"
                         f"{'、'.join(d['minimum_omitted'])}|{scale*d['maximum']:+.2f}|"
                         f"{'、'.join(d['maximum_omitted'])}|")
        lines.append("")
    bound = result["comparisons"]["both"].get("discordance_upper_95_iid")
    if bound is not None:
        lines += ["## 精度说明", "",
                  f"假设将来能取得独立同分布、具有共同不一致概率的配对样本，10 对主指标全都一致时，"
                  f"总体不一致率的单侧 95% Clopper–Pearson 上界为 1 − 0.05^(1/10) = {bound:.2%}。"
                  "这一示例衡量配对不一致概率。法律准确性、平均处理效应及人群推广需要各自的估计设计。", ""]
    lines += ["两种比较均属于已见数据后的描述。McNemar 值只使用不一致对。"
              "留一题的范围描述十个九题子集对同一统计量的影响。十题经过分层抽样且反复用于开发，"
              "独立验证仍需冻结样本、专业评阅与新生成。", "",
              "## 复核", "", "来源为同目录的 2026-12-31-争点双因素消融.json，"
              f"SHA-256 为 `{FINGERPRINT}`。逐一移除题目的全部差值见同名 JSON。"
              "在项目根目录运行 `.\\.venv\\Scripts\\python.exe scripts/issue_paired_sensitivity.py --check`。", ""]
    return "\n".join(lines)


def write_exclusive(files):
    if any(path.exists() for path in files):
        raise FileExistsError("报告已存在")
    created = []
    try:
        for path, data in files.items():
            with path.open("xb") as stream:
                created.append(path)
                stream.write(data)
    except BaseException:
        for path in reversed(created):
            path.unlink()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args()
    result = analyze(read_frozen(SOURCE, FINGERPRINT))
    md = markdown(result)
    files = {BASE.with_suffix(".md"): md.encode(), BASE.with_suffix(".json"): (
        json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()}
    if args.write:
        write_exclusive(files)
        print("配对报告已生成")
    elif args.check:
        if any(path.read_bytes() != expected for path, expected in files.items()):
            raise ValueError("配对报告复算不符")
        print("配对报告复算一致")
    else:
        print(md, end="")


if __name__ == "__main__":
    main()
