"""Offline audit of the four-arm issue ablation."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import summarize_ranked_pilot as pilot
from scripts.summarize_ranked_pilot import DATA, DATA_SHA, IDS, ROOT, RecordError, require

WORK = ROOT / "tests/_tmp/issue-ablation-20261231"
REPORT = ROOT / "reports/2026-12-31-争点双因素消融"
SETTINGS_SHA = "66dd989da0ff776818116a357ddbe3e09e673943ba37c22ada80cec0d68988f0"
ARMS = ("baseline", "guide", "check", "both")
ORDERS = [
    ["baseline", "guide", "both", "check"],
    ["guide", "check", "baseline", "both"],
    ["check", "both", "guide", "baseline"],
    ["both", "baseline", "check", "guide"],
]
WEIGHTS = {
    "both-baseline": (-1, 0, 0, 1), "guide-baseline": (-1, 1, 0, 0),
    "check-baseline": (-1, 0, 1, 0), "both-guide": (0, -1, 0, 1),
    "both-check": (0, 0, -1, 1), "interaction": (1, -1, -1, 1),
}
BAD = (OSError, ValueError, AttributeError, IndexError, KeyError, TypeError, OverflowError, sqlite3.Error)


def factors(arm):
    return dict(CIVIL_QA_ISSUE_GUIDE=arm in ("guide", "both"), CIVIL_QA_ISSUE_CHECK=arm in ("check", "both"))


def expected_arms():
    base = {"CIVIL_QA_" + s: "0" for s in (
        "NUMBER_QUESTION_EXEMPT OBS GUARD REF_BUDGET FINAL_BACKFILL DOMAIN_ROUTE RANKED_BRIEF "
        "MONEY_FORMAT MONEY_CONFLICT ANSWER_SHAPE BASIS_RETRY").split()}
    base.update(CIVIL_QA_FOCUSED="1", CIVIL_QA_EVENT_YEARS="1", CIVIL_QA_GROUNDED="1",
                CIVIL_QA_TURN_EVIDENCE="1", CIVIL_QA_ANSWER_QUALITY="off")
    return {arm: dict(base, **{k: str(int(v)) for k, v in factors(arm).items()}) for arm in ARMS}


def score(record, item, pos, arm):
    row = record["row"]
    flags = row["experiment_flags"]
    common = dict(pilot.FLAGS, CIVIL_QA_RANKED_BRIEF=False)
    require(flags == dict(common, **factors(arm)) and all(type(v) is bool for v in flags.values()), "实验开关错误")
    # Both new flags have already been checked. Reuse all original delivery and health checks.
    result = pilot.score(dict(record, row=dict(row, experiment_flags=common)), item, pos, arm)
    turns = []
    for t in record["turns"]:
        retries: Counter[str] = Counter()
        for check in t["verifications"]:
            step, status = check["step"], check["status"]
            require(status in ("pass", "retry", "give_up") and step.isidentifier(), "核验记录异常")
            if step == "issue_gap":
                require(arm in ("check", "both") and status == "retry", "争点打回与分组不符")
            if status == "retry":
                retries[step] += 1
        turns.append(dict(status=t["status"], hits=len(set(t["cited"]) & set(row["gold"])),
                          cited=len(set(t["cited"])), retries=dict(retries), searches=t["searches"]))
    result.update(turns=turns, input_tokens=sum(c["input_tokens"] for c in record["calls"]),
                  output_tokens=sum(c["output_tokens"] for c in record["calls"]))
    return result


def trace_turns(raw):
    events: list[dict] = []
    for line in raw.splitlines():
        e = json.loads(line)
        require((e["event"] == "start") == (not events) and e["seq"] == len(events)+1
                and (not events or events[0]["session"] == e["session"]), "逐问事件错位")
        events.append(e)
        if e["event"] in ("final", "blocked"):
            yield events
            events = []
    require(not events, "轨迹中断")


def check_trace(record, result, traces):
    for detail, turn, summary in zip(record["row"]["turn_details"], record["turns"], result["turns"], strict=True):
        events = next(traces, None)
        if not events or events[0]["question"] != detail["question"]:
            raise RecordError("问题轨迹不符")
        final = events[-1]
        terminal = "blocked" if final["event"] == "blocked" else final["status"]
        expected = "pass" if detail["status"] == "passed" else detail["status"]
        require(terminal == expected and (terminal in ("blocked", "degraded") or
                final["citations"] == detail["citations"]), "交付与轨迹不符")
        require(sum(e["event"] == "search" for e in events) == turn["searches"], "检索次数不符")
        reviews = []
        checks = [e for e in events if e["event"] == "verify"]
        for e, v in zip(checks, turn["verifications"], strict=True):
            require(all(e[k] == v[k] for k in ("attempt", "status", "step", "citations", "checks")), "验收轨迹不符")
            require(e.get("forced") == v.get("forced"), "强制交卷轨迹不符")
            # Capture stores only a subset of verify fields. The raw event owns issue_review.
            review = e.get("issue_review")
            if e["step"] == "issue_gap":
                require(review and review["findings"], "争点打回缺少触发依据")
            if review is not None:
                reasons = [x["reason"] for x in review["findings"]]
                require(record["mode"] in ("check", "both") and all(
                    reason in ("unseen", "uncited", "misbound", "unaddressed", "polarity") for reason in reasons),
                    "核查类别异常")
                reviews.append(dict(visible=review["visible"], issues=len(review["issues"]), reasons=reasons,
                                    rejected=e["step"] == "issue_gap"))
        summary["reviews"] = reviews


def audit_lane(folder, units):
    require((folder / "launched").is_file(), "启动标记缺失")
    trace = (folder / "traces/traces.eval.jsonl").read_bytes()
    traces = trace_turns(trace)
    calls, consecutive, previous = [], 0, None
    for name, record, result in units:
        if previous:
            gap = (datetime.fromisoformat(result["start"]) - datetime.fromisoformat(previous["start"])).total_seconds()
            # Start is wall time, elapsed is Windows 3.11 monotonic (one 15.625 ms tick).
            require(gap > 0 and gap + 1/64 + .002 >= previous["elapsed"], name + " 串行次序不符")
        previous = result
        consecutive = consecutive + 1 if result["calls"] and not result["successful"] else 0
        require(consecutive < 2, "连续两个单元无 HTTP 200")
        calls.extend(record["calls"])
        check_trace(record, result, traces)
    require({p.stem for p in folder.glob("*.started")} == {name for name, _, _ in units}, "题组分路异常")
    require(next(traces, None) is None, "多余问答轨迹")
    with closing(sqlite3.connect((folder / "OBS.db").resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        observed = [dict(r) for r in db.execute(
            "SELECT model,status_code,input_tokens,output_tokens,latency_ms FROM obs_spans "
            "WHERE type='generation' ORDER BY rowid")]
    require(calls == observed, "调用与观测不符")
    return dict(attempts=len(calls), trace_sha=sha256(trace).hexdigest())


def totals(rows):
    turns = [t for r in rows for t in r["turns"]]
    reviews = [review for t in turns for review in t.get("reviews", [])]
    gaps = [t for t in turns if t["retries"].get("issue_gap")]
    retries: Counter[str] = Counter()
    for t in turns:
        retries.update(t["retries"])
    return dict(pilot.totals(rows), searches=sum(t["searches"] for t in turns),
                elapsed=round(sum(r["elapsed"] for r in rows), 3),
                input_tokens=sum(r["input_tokens"] for r in rows), output_tokens=sum(r["output_tokens"] for r in rows),
                statuses=dict(Counter(t["status"] for t in turns)), retries=dict(retries),
                gap_turns=len(gaps), gap_then_pass=sum(t["status"] == "passed" for t in gaps),
                reviews=len(reviews), findings=dict(Counter(x for review in reviews for x in review["reasons"])))


def comparison(observed):
    metrics = {}
    for arm, rows in observed.items():
        t = totals(rows)
        metrics[arm] = {k: t[k] for k in ("primary", "passed_hit", "passed", "turns_passed", "searches", "tokens", "calls")}
        metrics[arm].update(recall=pilot.macro(rows, "gold"), precision=pilot.macro(rows, "cited"),
                            elapsed=sum(Fraction(str(r["elapsed"])) for r in rows))
    exact = {label: {k: sum(w * metrics[arm][k] for arm, w in zip(ARMS, weights, strict=True))
                     for k in metrics["baseline"]} for label, weights in WEIGHTS.items()}
    d = exact["both-baseline"]
    return (d["primary"] > 0 and d["passed"] >= 0 and d["precision"] >= 0,
            {name: {k: round(float(v), 9) if isinstance(v, Fraction) else v for k, v in values.items()}
             for name, values in exact.items()})


def summarize(work, data):
    raw = data.read_bytes()
    require(sha256(raw).hexdigest() == DATA_SHA, "题库指纹异常")
    items = {r["id"]: r for r in map(json.loads, raw.splitlines())}
    require(sum(len(pilot.questions(items[q])) for q in IDS) == 12, "题库问数错误")
    errors: list[str] = []
    warnings: list[str] = []
    pairs: list[dict] = []
    lock = work / "settings.json"
    blob = lock.read_bytes() if lock.is_file() else b""
    fingerprint = sha256(blob).hexdigest()
    if fingerprint != SETTINGS_SHA:
        errors.append("冻结清单缺失或指纹变化")
    else:
        s = json.loads(blob)
        if not (s["orders"] == ORDERS and s["workers"] == 4 and s["arms"] == expected_arms()
                and s["data_sha"] == DATA_SHA and s["ids"] == IDS and s["model"] == pilot.MODEL):
            errors.append("冻结清单与登记不符")
    if (work / "pause").exists():
        errors.append("存在全局停止标记")
    if not (work / "batch-1/http-200").is_file():
        errors.append("第一路 HTTP 200 标记缺失")
    names = {f"{qid}-{arm}" for qid in IDS for arm in ARMS}
    if {p.name for p in (work / "claims").glob("*") if p.is_file()} != names:
        errors.append("领取记录不全或异常")
    if any(work.glob("batch-*/*.invalid.json")) or any(
            p.name not in {name+".json" for name in names} for p in (work / "pairs").glob("*")):
        errors.append("额外或无效题组记录")
    observed: dict[str, list[dict]] = {arm: [] for arm in ARMS}
    units: list[list[tuple]] = [[] for _ in ORDERS]
    for pos, qid in enumerate(IDS, 1):
        lane = (pos-1) % 4
        item = items[qid]
        pair = dict(id=qid, position=pos, category=item["category"], order=ORDERS[lane])
        pairs.append(pair)
        for arm in ORDERS[lane]:
            name = qid+"-"+arm
            path = work / "pairs" / (name+".json")
            if not path.is_file():
                errors.append(f"{qid} {arm} 缺失")
                continue
            try:
                payload = path.read_bytes()
                record = json.loads(payload)
                result = score(record, item, pos, arm)
            except BAD as exc:
                errors.append(f"{qid} {arm} " + (str(exc) if isinstance(exc, RecordError) else "记录异常"))
                continue
            result["sha256"] = sha256(payload).hexdigest()
            units[lane].append((name, record, result))
            observed[arm].append(result)
            pair[arm] = result
            for code, count in result["failures"].items():
                target = errors if code in ("401", "403", "404", "429") else warnings
                target.append(f"{qid} {arm} 有 {count} 次" + ("未记录 HTTP 状态" if code == "unknown" else " HTTP "+code))
        if all(arm in pair for arm in ARMS):
            pair["delta"] = int(pair["both"]["primary"]) - int(pair["baseline"]["primary"])
            pair["gained"] = sorted(set(pair["baseline"]["missing"]) - set(pair["both"]["missing"]))
            pair["lost"] = sorted(set(pair["both"]["missing"]) - set(pair["baseline"]["missing"]))
    batches = {}
    for n, batch in enumerate(units, 1):
        try:
            batches[n] = audit_lane(work / f"batch-{n}", batch)
        except BAD as exc:
            errors.append(f"第 {n} 路 " + (str(exc) if isinstance(exc, RecordError) else "观测库或问答轨迹缺失或异常"))
    paired = sum("delta" in pair for pair in pairs)
    eligible, contrasts = comparison(observed) if paired == len(IDS) and not errors else (None, {})
    return dict(settings_sha=fingerprint, data_sha=DATA_SHA, model=pilot.MODEL, errors=errors, warnings=warnings,
                eligible=eligible, paired=paired, pairs=pairs, batches=batches, contrasts=contrasts,
                observed={arm: totals(rows) for arm, rows in observed.items()})


def markdown(r):
    decision = {True: "满足预登记的下一步条件", False: "未满足预登记的下一步条件", None: "有缺失或异常，不能作扩大判断"}
    lines = ["# 争点核对双因素消融", "", f"四组均有可读记录的题目共 {r['paired']} / 10 道。{decision[r['eligible']]}。",
             "", f"模型为 {pilot.MODEL}。每组计划 10 题、12 问。按程序验收和交付正文的累计引用计分。"
             "主指标要求每问均通过且覆盖整题全部参考。命中要求每问均通过且至少引用一条参考。"
             "宏指标按题去重后等权平均，空引用记零。表中含各组可读记录，若批次不完整，不解释组间差异。", "",
             "|组别|题数|主指标|命中|每问均通过的题数|通过问数 / 总问数|宏召回|宏精确|",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for arm, a in r["observed"].items():
        lines.append(f"|{arm}|{a['n']}|{a['primary']}|{a['passed_hit']}|{a['passed']}|{a['turns_passed']} / "
                     f"{a['turns']}|{pilot.percent(a['recall'])}|{pilot.percent(a['precision'])}|")
    if r["contrasts"]:
        lines += ["", "## 登记对照", "", "主要对照为 both 减 baseline。只有主指标提高且每问均通过题数和宏精确均不下降，"
                  "才考虑下一步。使用未舍入分数判定。交互为 both − guide − check + baseline。", "",
                  "|对照|主指标差（题）|通过差（题）|宏召回差（百分点）|宏精确差（百分点）|",
                  "|---|---:|---:|---:|---:|---:|"]
        for label, d in r["contrasts"].items():
            lines.append(f"|{label}|{d['primary']:+d}|{d['passed']:+d}|{100*d['recall']:+.2f}|{100*d['precision']:+.2f}|")
    lines += ["", "## 逐题交付", "", "单元格为每问状态及累计命中数 / 参考数。变化仅比较主要对照的完整覆盖。",
              "", "|题号|baseline|guide|check|both|变化|", "|---|---|---|---|---|---|"]
    for pair in r["pairs"]:
        cells = [pair["id"]]
        for arm in ARMS:
            a = pair.get(arm)
            cells.append(f"{' / '.join(a['statuses'])} · {a['hits']}/{a['gold']}" if a else "缺失")
        cells.append({1: "增益", 0: "持平", -1: "损失", None: "未配齐"}[pair.get("delta")])
        lines.append("|"+"|".join(cells)+"|")
    lines += ["", "## 用量与过程", "", "|组别|检索|HTTP 200 / 观测尝试|观测 token|累计秒|争点打回次数|涉及问数|最终通过问数|",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for arm, a in r["observed"].items():
        lines.append(f"|{arm}|{a['searches']}|{a['successful']} / {a['calls']}|{a['tokens']}|{a['elapsed']:.3f}|"
                     f"{a['retries'].get('issue_gap',0)}|{a['gap_turns']}|{a['gap_then_pass']}|")
    lines += ["", "最后一列仅统计出现争点打回后该问最终通过的数量，不能推断因果。累计秒为各题耗时之和。"
              "Windows 起点和计时使用不同钟，先后顺序严格递增，耗时重叠核查容许一个 15.625 毫秒时钟周期及 2 毫秒舍入。"
              "HTTP 状态与自动验收分开统计，缺少状态无法确认送达。观测用量不能直接推算账单。", ""]
    for arm, a in r["observed"].items():
        retries = "、".join(f"{k} {v}" for k, v in sorted(a["retries"].items())) or "无"
        findings = "、".join(f"{k} {v}" for k, v in sorted(a["findings"].items())) or "无"
        lines.append(f"- {arm} 的验收打回为 {retries}。留存争点复核 {a['reviews']} 次，记录的提示为 {findings}。")
    if r["errors"] or r["warnings"]:
        lines += ["", "## 异常与缺失", ""] + ["- "+msg for msg in r["errors"] + r["warnings"]]
    lines += ["", "材料来自 tests/_tmp/issue-ablation-20261231 下的冻结记录，仅用于重复开发题上的诊断。"
              "打回草稿不计入最终引用。结果不能外推或与历史数据合并，程序通过和覆盖不等于法律正确。", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    result = summarize(WORK, DATA)
    text = markdown(result)
    files = {REPORT.with_suffix(".md"): text.encode(), REPORT.with_suffix(".json"): (
        json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False)+"\n").encode()}
    if args.check:
        for path, raw in files.items():
            require(path.is_file() and path.read_bytes() == raw, "复算不一致或报告缺失")
        print("JSON 与 Markdown 复算一致")
    elif args.write:
        require(not any(path.exists() for path in files), "已有报告，拒绝覆盖")
        for path, raw in files.items():
            with path.open("xb") as stream:
                stream.write(raw)
            print(path)
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
