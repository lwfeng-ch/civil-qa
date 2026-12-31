"""离线复算预登记十题对照。默认打印，--write 独占新建两份报告，--check 逐字节复核。"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/eval/case_testset_v1.1.jsonl"
WORK = ROOT / "tests/_tmp/ranked-pilot-20261231"
REPORT = ROOT / "reports/2026-12-31-十题排序试验"
DATA_SHA = "6b321612a47759667ab0fc35a9a87b57b68c9aaa2081cb59348b6735202bd4fe"
# 在采集过程中固定本次 settings.json，复算不依赖当前工作树的配置、模型或环境变量。
SETTINGS_SHA = "575395ac720b7209c6fa30a4b5674099cbe72019f7a141aa99b413e5c79ce210"
IDS = "T58 T92 T01 T91 T65 T53 T43 T29 T18 T47".split()
ARMS = ("baseline", "ranked")
MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
CATEGORIES = {"single": "单问", "multi": "多轮", "cross": "跨域", "adversarial": "对抗"}
FLAGS = {
    "CIVIL_QA_" + name: enabled
    for enabled, names in (
        (True, "TURN_EVIDENCE FOCUSED GROUNDED EVENT_YEARS FAIR"),
        (False, "BASIS_RETRY ANSWER_SHAPE MONEY_FORMAT MONEY_CONFLICT"),
    )
    for name in names.split()
}


class RecordError(ValueError):
    """Safe to display without copying any untrusted question or answer text."""


def require(ok, reason):
    if not ok:
        raise RecordError(reason)


def questions(item):
    return item.get("turns") or [item["question"]]


def combine_health(states):
    # 仅用于本试验已校验的三种状态，语义与 app.eval_health.combine_health 一致。
    return "degraded" if "degraded" in states else "healthy" if "healthy" in states else "no_search"


def validate_health(record):
    turn_states = []
    for turn in record["turns"]:
        layers = turn["layers"]
        require(turn["checks"] == [] and isinstance(layers, list)
                and type(turn["searches"]) is int and len(layers) == turn["searches"], "检索轨迹异常")
        states = []
        for layer in layers:
            rerank = layer["rerank_status"]
            require(layer["vector_status"] == "healthy"
                    and rerank in ("healthy", "too_few_candidates", "low_spread"), "检索层异常")
            expected = "degraded" if rerank == "low_spread" else "healthy"
            require(layer["retrieval_status"] == expected, "检索层与单次检索状态不符")
            states.append(expected)
        state = combine_health(states)
        require(turn["health"] == state, "单次检索与逐问健康状态不符")
        turn_states.append(state)
    require(record["retrieval_health"] == combine_health(turn_states), "逐问与整题健康状态不符")


def score(record, item, position, arm):
    row, turns, calls = record["row"], record["turns"], record["calls"]
    require((record["position"], record["mode"], row["id"], row["category"]) ==
            (position, arm, item["id"], item["category"]), "题号、分组或顺序不符")
    expected = dict(FLAGS, CIVIL_QA_RANKED_BRIEF=arm == "ranked")
    flags = row["experiment_flags"]
    require(flags == expected and all(type(v) is bool for v in flags.values()), "实验开关不符")
    gold = set(item["gold_articles"])
    require(gold and set(row["gold"]) == gold and row["question"] == item["question"], "参考或问题不符")
    details = row["turn_details"]
    require(len(details) == len(turns) == len(questions(item)), "轮数不符")
    validate_health(record)
    cited, statuses = set(), []
    for detail, turn, question in zip(details, turns, questions(item), strict=True):
        status, answer = detail["status"], detail["answer"]
        require(status in ("passed", "blocked", "degraded", "give_up") and status == turn["status"]
                and detail["question"] == question and isinstance(answer, str)
                and (status != "passed" or answer.strip()), "逐问交付异常")
        require(isinstance(detail["citations"], list) and detail["citations"] == turn["cited"]
                and all(isinstance(a, str) and a for a in turn["cited"]), "逐问引用不符")
        cited.update(turn["cited"])
        statuses.append(status)
    passed = statuses.count("passed") == len(statuses)
    require(row["all_turns_passed"] is passed and row["status"] == statuses[-1]
            and row["answer"] == details[-1]["answer"], "整题与逐问交付不符")
    hits = gold & cited
    require(set(row["citations"]) == cited and row["recall"] == round(len(hits) / len(gold), 4)
            and row["precision"] == (round(len(hits) / len(cited), 4) if cited else None), "累计判分不符")
    require(isinstance(calls, list) and (calls or set(statuses) == {"blocked"}), "缺少调用")
    require(all(call["model"] == MODEL for call in calls), "模型不符")
    usage = [call[k] for call in calls for k in ("input_tokens", "output_tokens")]
    require(all(type(n) is int and n >= 0 for n in usage) and sum(usage) == record["measured"], "用量不符")
    codes = [c["status_code"] for c in calls]
    require(all(c is None or type(c) is int for c in codes), "调用码异常")
    require(datetime.fromisoformat(record["start"]).tzinfo is None and 0 <= record["elapsed"] < float("inf"),
            "时间无效")
    return dict(start=record["start"], elapsed=record["elapsed"], statuses=statuses, passed=passed,
                passed_hit=passed and bool(hits), primary=passed and hits == gold, hits=len(hits),
                gold=len(gold), cited=len(cited), missing=sorted(gold - cited),
                retrieval_health=record["retrieval_health"], searches=sum(t["searches"] for t in turns),
                calls=len(calls), successful=codes.count(200), tokens=sum(usage),
                failures=dict(Counter("unknown" if c is None else str(c) for c in codes if c != 200)))


def macro(rows, denominator):
    # 判据使用未舍入的分数，防止不同的离散引用比率在浮点求和或四舍五入后变成平局。
    return sum(Fraction(r["hits"], r[denominator] or 1) for r in rows) / len(rows)


def totals(rows):
    counts = {k: sum(r[k] for r in rows) for k in ("primary", "passed_hit", "passed", "calls", "successful", "tokens")}
    return dict(counts, n=len(rows), turns=sum(len(r["statuses"]) for r in rows),
                turns_passed=sum(r["statuses"].count("passed") for r in rows),
                recall=round(float(macro(rows, "gold")), 6) if rows else None,
                precision=round(float(macro(rows, "cited")), 6) if rows else None)


def summarize(work, data):
    raw = data.read_bytes()
    require(sha256(raw).hexdigest() == DATA_SHA, "题库指纹不符，拒绝更换样本")
    items = {r["id"]: r for r in map(json.loads, raw.splitlines())}
    errors, warnings, pairs = [], [], []
    observed: dict[str, list[dict]] = {arm: [] for arm in ARMS}
    settings = work / "settings.json"
    fingerprint = sha256(settings.read_bytes()).hexdigest() if settings.is_file() else None
    if fingerprint != SETTINGS_SHA:
        errors.append("冻结清单缺失或指纹不符，无法确认运行配置")
    if (work / "pause").exists():
        errors.append("存在停止标记")
    directory = work / "pairs"
    expected = {f"{qid}-{arm}.json" for qid in IDS for arm in ARMS}
    extras = sorted(p.name for p in directory.glob("*") if p.name not in expected)
    invalid = sorted(p.name for p in work.glob("batch-*/*.invalid.json"))
    if invalid or extras:
        errors.append("额外或无效记录 " + "、".join(invalid + extras))
    for pos, qid in enumerate(IDS, 1):
        item = items[qid]
        pair = dict(id=qid, category=item["category"], paired=False)
        pairs.append(pair)
        for arm in ARMS:
            path = directory / f"{qid}-{arm}.json"
            label = f"{qid} {arm}"
            if not path.is_file():
                errors.append(label + " 缺失")
                continue
            try:
                payload = path.read_bytes()
                result = score(json.loads(payload), item, pos, arm)
            except (OSError, KeyError, TypeError, AttributeError, IndexError, OverflowError, ValueError) as exc:
                reason = str(exc) if isinstance(exc, RecordError) else "格式或字段异常"
                errors.append(f"{label} {reason}")
                continue
            result["sha256"] = sha256(payload).hexdigest()
            pair[arm] = result
            observed[arm].append(result)
            if any(code in result["failures"] for code in ("401", "403", "404", "429")):
                errors.append(label + " 鉴权、端点异常或限流")
            if result["calls"] and not result["successful"]:
                warnings.append(label + " 无 HTTP 200，按实际交付保留此题")
        if all(arm in pair for arm in ARMS):
            first, second = (pair[a] for a in (ARMS if pos % 2 else ARMS[::-1]))
            gap = (datetime.fromisoformat(second["start"]) - datetime.fromisoformat(first["start"])).total_seconds()
            if gap <= 0 or gap + 0.002 < first["elapsed"]:
                errors.append(qid + " 两组先后顺序或串行时间异常")
                continue
            pair["paired"] = True
            pair["delta"] = int(pair["ranked"]["primary"]) - int(pair["baseline"]["primary"])
    # 每路按登记顺序独立计数。单个单元没有 HTTP 200 只报告，连续两个才触发中断。
    for worker in range(4):
        consecutive = 0
        for pair in pairs[worker::4]:
            for arm in (ARMS if worker % 2 == 0 else ARMS[::-1]):
                result = pair.get(arm)
                consecutive = consecutive + 1 if result and result["calls"] and not result["successful"] else 0
                if consecutive == 2:
                    errors.append(f"第 {worker + 1} 路连续两个答题单元无 HTTP 200")
    paired = [p for p in pairs if p["paired"]]
    baseline, ranked = ([p[a] for p in paired] for a in ARMS)
    a, b = totals(baseline), totals(ranked)
    eligible = None
    if not errors and len(paired) == len(IDS):
        eligible = (b["primary"] > a["primary"] and b["passed"] >= a["passed"]
                    and macro(ranked, "cited") >= macro(baseline, "cited"))
    groups = {c: {arm: totals([p[arm] for p in paired if p["category"] == c]) for arm in ARMS}
              for c in CATEGORIES}
    return dict(model=MODEL, settings_sha=fingerprint, data_sha=DATA_SHA, planned=len(IDS),
                planned_turns=sum(len(questions(items[i])) for i in IDS), paired=len(paired),
                eligible=eligible, errors=errors, warnings=warnings,
                observed={arm: totals(rows) for arm, rows in observed.items()},
                paired_totals=dict(baseline=a, ranked=b), groups=groups, pairs=pairs)


def percent(value):
    return "—" if value is None else f"{value:.2%}"


def markdown(report):
    decision = {True: "满足预登记的扩大试验条件", False: "未满足扩大试验条件",
                None: "记录不完整或存在异常，无法判定扩大试验条件"}[report["eligible"]]
    lines = ["# 十题候选排序对照", "",
             f"每组计划 {report['planned']} 题、{report['planned_turns']} 问。可配对 {report['paired']} 题。{decision}。",
             "", f"模型为 {MODEL}。下表仅描述可配对题。主指标要求每问均通过且累计引用覆盖全部参考条文，"
             "命中要求每问均通过且至少引用一条参考。宏指标在各题累计引用去重后计算，空集记零。", "",
             "|组别|题数|主指标|命中|每问均通过的题数|通过问数 / 总问数|宏召回|宏精确|HTTP 200 / 观测尝试|观测 token|",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name, r in zip(("基线", "新排序"), (report["paired_totals"][a] for a in ARMS)):
        lines.append(f"|{name}|{r['n']}|{r['primary']}|{r['passed_hit']}|{r['passed']}|"
                     f"{r['turns_passed']} / {r['turns']}|{percent(r['recall'])}|{percent(r['precision'])}|"
                     f"{r['successful']} / {r['calls']}|{r['tokens']}|")
    lines += ["", "扩大条件为主指标提高，且每问均通过的题数和宏精确均不降低。判定使用未舍入分数。", "",
              "逐题列出各问状态、累计命中条数 / 参考条数及累计去重引用数。变化列只比较主指标。", "",
              "|题号|类别|基线|新排序|变化|", "|---|---|---|---|---|"]
    anomalies = []
    for pair in report["pairs"]:
        cells = [pair["id"], CATEGORIES[pair["category"]]]
        for arm in ARMS:
            r = pair.get(arm)
            if not r:
                cells.append("无可用记录")
                continue
            cells.append(f"{' / '.join(r['statuses'])} · {r['hits']}/{r['gold']} · 引 {r['cited']}")
            for code, count in r["failures"].items():
                label = "未记录 HTTP 状态" if code == "unknown" else f"HTTP {code}"
                anomalies.append(f"- {pair['id']} {arm} 有 {count} 次尝试{label}。")
        cells.append({1: "增益", -1: "损失", 0: "持平", None: "未配对"}[pair.get("delta")])
        lines.append("|" + "|".join(cells) + "|")
    lines += ["", "HTTP 200 仅表示接口返回该状态码。内容是否通过按逐问交付记录计算。"
              "缺少 HTTP 状态可能源于超时或本地拦截，不能据此认定请求已送达。"]
    if anomalies:
        lines += [""] + anomalies
    lines.extend("- " + warning for warning in report["warnings"])
    if report["errors"]:
        lines += ["", "## 缺失与异常", ""]
        for arm in ARMS:
            r = report["observed"][arm]
            lines.append(f"- {arm} 可读取 {r['n']} 题，含未配对记录共观测 {r['calls']} 次尝试、{r['tokens']} token。")
        lines.extend("- " + e for e in report["errors"])
    lines += ["", "来源为 tests/_tmp/ranked-pilot-20261231 下的冻结清单与逐题记录。"
              "同名 JSON 含分组、逐题记录指纹与失败调用信息。观测用量仅计入可校验记录，不能据此推算账单。",
              "", "这是固定开发题上的链路检查。两组检索轨迹可能不同。自动通过和参考覆盖不能替代人工法律评判，"
              "结果不能外推，也不能并入原 100 对。", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--write", action="store_true")
    action.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    report = summarize(WORK, DATA)
    md = markdown(report)
    files = {REPORT.with_suffix(".md"): md, REPORT.with_suffix(".json"): json.dumps(
        report, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"}
    if args.check:
        for path, content in files.items():
            if not path.is_file() or path.read_bytes() != content.encode():
                parser.error(f"复算不一致或文件不存在 {path.name}")
        print("JSON 与 Markdown 复算一致")
    elif args.write:
        if any(path.exists() for path in files):
            parser.error("报告已存在，拒绝覆盖")
        REPORT.parent.mkdir(exist_ok=True, parents=True)
        for path, content in files.items():
            with path.open("xb") as stream:
                stream.write(content.encode())
            print(path)
    else:
        print(md, end="")


if __name__ == "__main__":
    main()
