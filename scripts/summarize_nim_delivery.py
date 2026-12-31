"""离线复核 Super VL 两组交付。默认预览，--write 独占新建，--check 逐字节复算。"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import audit_issue_delivery as delivery, summarize_issue_ablation as ablation
from scripts import summarize_ranked_pilot as pilot
from scripts.summarize_ranked_pilot import DATA, DATA_SHA, IDS, ROOT, RecordError, require

WORK = ROOT / "tests/_tmp/nim-delivery-isolated-20270101"
REPORT = ROOT / "reports/2027-01-01-Super交付配对"
SETTINGS_SHA = "edbc93a31fd3bbc18e42fa42cfc1e3717fe2aadd215aac053c5cd51b996220c3"
ARMS = ("baseline", "revised")
ORDERS = [list(ARMS if lane % 2 == 0 else ARMS[::-1]) for lane in range(4)]
STOP_CODES = {"401", "402", "403", "404", "429"}
LOSSES = ("not_retrieved", "not_kept", "kept_unused")


def switches(arm):
    enabled = arm == "revised"
    return dict(CIVIL_QA_ISSUE_GUIDE=False, CIVIL_QA_ISSUE_CHECK=enabled, CIVIL_QA_ISSUE_PARAGRAPH=enabled,
                CIVIL_QA_ISSUE_MIXED=enabled)


def expected_arms():
    base = ablation.expected_arms()["baseline"]
    return {arm: dict(base, **{k: str(int(v)) for k, v in switches(arm).items()}) for arm in ARMS}


def usage(calls):
    codes = Counter("unknown" if c["status_code"] is None else str(c["status_code"]) for c in calls)
    return dict(calls=len(calls), http=dict(codes), input_tokens=sum(c["input_tokens"] for c in calls),
                output_tokens=sum(c["output_tokens"] for c in calls))


def score(record, item, pos, arm):
    flags = record["row"]["experiment_flags"]
    common = dict(pilot.FLAGS, CIVIL_QA_RANKED_BRIEF=False)
    require(flags == dict(common, **switches(arm)) and all(type(v) is bool for v in flags.values()), "实验开关不符")
    # 先核对本轮全部开关，再把旧评分器识别的公共部分交给它。
    row = dict(record["row"], experiment_flags=common)
    result = pilot.score(dict(record, row=row), item, pos, arm)
    turns = []
    for t in record["turns"]:
        retries = Counter()
        for check in t["verifications"]:
            status, step = check["status"], check["step"]
            require(status in ("pass", "give_up", "retry") and step.isidentifier(), "验收状态异常")
            if step == "issue_gap":
                require(arm == "revised" and status == "retry", "争点打回与分组不符")
            if status == "retry":
                retries[step] += 1
        turns.append(dict(status=t["status"], hits=len(set(row["gold"]) & set(t["cited"])),
                          cited=len(set(t["cited"])), retries=dict(retries), searches=t["searches"]))
    return dict(result, **usage(record["calls"]), turns=turns)


def reviews(events, turn, arm):
    summaries = []
    checks = (e for e in events if e["event"] == "verify")
    for e, check in zip(checks, turn["verifications"], strict=True):
        require(e.get("forced") == check.get("forced"), "强制交卷标记不符")
        review = e.get("issue_review")
        rejected = e["step"] == "issue_gap"
        if rejected:
            require(review and review["findings"], "争点打回无依据")
        if review is not None:
            reasons = [f["reason"] for f in review["findings"]]
            require(arm == "revised" and all(r in {"unseen", "uncited", "misbound", "unaddressed",
                                                    "polarity", "mixed_weak"} for r in reasons), "核对类别不符")
            summaries.append(dict(rejected=rejected, reasons=reasons, linked=len(review["paragraph_linked"])))
    return summaries


def audit_lane(folder, units, obs, batch):
    require((folder / "launched").is_file(), "启动标记缺失")
    trace = (folder / "traces/traces.eval.jsonl").read_bytes()
    batch["trace_sha"] = sha256(trace).hexdigest()
    traces = ablation.trace_turns(trace)
    previous, consecutive = None, 0
    for name, record, result in units:
        if previous:
            gap = (datetime.fromisoformat(result["start"]) - datetime.fromisoformat(previous["start"])).total_seconds()
            # 对齐旧四组复核的 Windows 单调钟周期和毫秒舍入容差。
            require(gap > 0 and gap + 1/64 + .002 >= previous["elapsed"], name + " 串行次序不符")
        previous = result
        consecutive = consecutive + 1 if result["calls"] and not result["successful"] else 0
        require(consecutive < 2, "连续两单元无 HTTP 200")
        events = list(islice(traces, len(record["turns"])))
        # 按 session 对齐逐问终态、引文、检索块和 OBS 调用。这里不以打回稿填补交付。
        checked = delivery.assess(record, iter(events), obs)
        require(checked["primary"] == result["primary"] and len(checked["hits"]["cited"]) == result["hits"],
                "交付与逐问核对不符")
        for raw, t, saved, detail in zip(events, result["turns"], record["turns"], checked["turns"], strict=True):
            t.update(stages=detail["hits"], calls=detail["calls"], non_200=detail["non_200"],
                     reviews=reviews(raw, saved, record["mode"]))
        result.update(stages=checked["hits"], losses=checked["missing"])
    require({p.stem for p in folder.glob("*.started")} == {n for n, _, _ in units}, "分路启动记录不符")
    require(next(traces, None) is None and next(obs, None) is None, "多余轨迹或观测")


def totals(rows):
    audited = [r for r in rows if "stages" in r]
    turns = [t for r in rows for t in r["turns"]]
    codes = Counter()
    for r in rows:
        codes.update(r["http"])
    return dict(ablation.totals(rows), http=dict(codes),
                turns_passed_hit=sum(t["status"] == "passed" and t["hits"] > 0 for t in turns),
                linked=sum(v["linked"] for t in turns for v in t.get("reviews", [])),
                audited=len(audited), references_total=sum(r["gold"] for r in audited),
                references={s: sum(len(r["stages"][s]) for r in audited) for s in delivery.STAGES},
                complete={s: sum(len(r["stages"][s]) == r["gold"] for r in audited) for s in delivery.STAGES},
                missing={s: sum(len(r["losses"][s]) for r in audited) for s in LOSSES})


def comparison(pairs, observed):
    base, revised = ([pair[a] for pair in pairs] for a in ARMS)
    b, r = (observed[a] for a in ARMS)
    # 保留精确分数直至判定，避免宏精确舍入后误判持平。
    precision = pilot.macro(revised, "cited") - pilot.macro(base, "cited")
    recall = pilot.macro(revised, "gold") - pilot.macro(base, "gold")
    eligible = r["primary"] > b["primary"] and r["passed"] >= b["passed"] and precision >= 0
    counts = Counter(pair["delta"] for pair in pairs)
    delta = {k: r[k] - b[k] for k in ("primary", "passed", "passed_hit", "turns_passed", "calls", "tokens")}
    return eligible, dict(delta, wins=counts[1], losses=counts[-1], ties=counts[0],
                          recall=round(float(recall), 9), precision=round(float(precision), 9))


def check_plan(work, errors):
    lock = work / "settings.json"
    raw = lock.read_bytes() if lock.is_file() else b""
    fingerprint = sha256(raw).hexdigest()
    source = {}
    if fingerprint != SETTINGS_SHA:
        errors.append("冻结清单缺失或指纹不符")
    else:
        s = json.loads(raw)
        if not (s["orders"] == ORDERS and s["workers"] == 4 and s["arms"] == expected_arms()
                and s["data_sha"] == DATA_SHA and s["ids"] == IDS and s["model"] == pilot.MODEL):
            errors.append("冻结清单与登记不符")
        source = {key: s[key] for key in ("snapshot_sha", "app_sha", "isolated_runner_sha", "runner_sha",
                                         "registration_sha", "recovery_sha")}
        archive = work / "application.zip"
        if not archive.is_file() or sha256(archive.read_bytes()).hexdigest() != source["snapshot_sha"]:
            errors.append("应用快照缺失或指纹不符")
    if (work / "pause").exists():
        errors.append("存在停止标记")
    if not (work / "batch-1/http-200").is_file():
        errors.append("第一路 HTTP 200 标记缺失")
    names = {f"{qid}-{arm}" for qid in IDS for arm in ARMS}
    if {p.name for p in (work / "claims").glob("*") if p.is_file()} != names:
        errors.append("领取记录不符")
    if any(work.glob("batch-*/*.invalid.json")) or any(
            p.name not in {n + ".json" for n in names} for p in (work / "pairs").glob("*")):
        errors.append("有无效或额外题组记录")
    if {p.name for p in work.glob("batch-*") if p.is_dir()} != {f"batch-{i}" for i in range(1, 5)}:
        errors.append("分路目录不符")
    return fingerprint, source


def summarize(work, data):
    raw = data.read_bytes()
    require(sha256(raw).hexdigest() == DATA_SHA, "题库指纹不符")
    items = {q["id"]: q for q in map(json.loads, raw.splitlines()) if q["id"] in IDS}
    require(sum(len(pilot.questions(items[q])) for q in IDS) == 12, "问数不符")
    errors, warnings, pairs = [], [], []
    fingerprint, source = check_plan(work, errors)
    units = [[] for _ in ORDERS]
    for pos, qid in enumerate(IDS, 1):
        lane = (pos-1) % 4
        pair = dict(id=qid, position=pos, order=ORDERS[lane], category=items[qid]["category"])
        pairs.append(pair)
        for arm in ORDERS[lane]:
            name = qid + "-" + arm
            path = work / "pairs" / (name + ".json")
            if not path.is_file():
                errors.append(name + " 缺失")
                continue
            try:
                blob = path.read_bytes()
                record = json.loads(blob)
                result = score(record, items[qid], pos, arm)
            except ablation.BAD as exc:
                errors.append(name + " " + (str(exc) if isinstance(exc, RecordError) else "记录异常"))
                continue
            result["sha256"] = sha256(blob).hexdigest()
            units[lane].append((name, record, result))
            pair[arm] = result
            for code, n in result["failures"].items():
                messages = errors if code in STOP_CODES else warnings
                messages.append(f"{name} 有 {n} 次" + ("未记录 HTTP 状态" if code == "unknown" else " HTTP " + code))
        if all(arm in pair for arm in ARMS):
            b, r = (pair[a] for a in ARMS)
            pair.update(delta=int(r["primary"]) - int(b["primary"]),
                        gained=sorted(set(b["missing"]) - set(r["missing"])),
                        lost=sorted(set(r["missing"]) - set(b["missing"])))

    batches, calls = {}, []
    for lane, group in enumerate(units, 1):
        folder = work / f"batch-{lane}"
        try:
            # 先保存可读观测的全部用量，包括停机前来不及写入 pairs 的调用。
            obs = list(delivery.observations(folder / "OBS.db"))
            attempts = [c for turn in obs for c in turn["calls"]]
            batches[str(lane)] = batch = usage(attempts)
            calls.extend(attempts)
            require(lane != 1 or batch["http"].get("200"), "第一路无 HTTP 200")
            audit_lane(folder, group, iter(obs), batch)
        except ablation.BAD as exc:
            errors.append(f"第 {lane} 路 " + (str(exc) if isinstance(exc, RecordError) else "轨迹或观测异常"))
    observed = {arm: totals([p[arm] for p in pairs if arm in p]) for arm in ARMS}
    paired = sum("delta" in pair for pair in pairs)
    eligible, delta = comparison(pairs, observed) if paired == len(IDS) and not errors else (None, {})
    return dict(settings_sha=fingerprint, source=source, data_sha=DATA_SHA, model=pilot.MODEL, errors=errors, warnings=warnings,
                eligible=eligible, paired=paired, pairs=pairs, observed=observed, comparison=delta,
                batches=batches, obs=usage(calls))


def counts(values):
    return "、".join(f"{k} × {v}" for k, v in sorted(values.items())) or "无"


def markdown(report):
    decision = {None: "资料缺失或异常，不能按子集判断", True: "满足登记的下一步条件",
                False: "未满足登记的下一步条件，保留原默认配置"}[report["eligible"]]
    lines = ["# Super VL 同题交付配对", "",
             f"两组均有可读记录的题目共 {report['paired']} / 10 道。{decision}。", "",
             f"两组均以 {pilot.MODEL} 重新作答，每组计划 10 题 12 问。baseline 沿用原流程，"
             "revised 同时开启争点、段内和并引核对。两组均关闭生成前争点提示。", "",
             "首批因运行时工作树变化暂停，仅有一个单元，原记录保留。根据隔离重启登记，"
             "以下比较和用量只统计重新冻结应用快照后独立运行的批次。", "",
             "主指标要求每问均通过且累计引用覆盖整题全部参考。命中要求每问均通过且累计命中至少一条。"
             "宏召回和宏精确按整题去重后等权平均，空引用记零。表中保留可读记录，包括未通过题。", "",
             "|组别|题数|主指标|命中题数|每问均通过题数|通过问数 / 总问数|通过且命中问数|宏召回|宏精确|",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for arm, r in report["observed"].items():
        lines.append(f"|{arm}|{r['n']}|{r['primary']}|{r['passed_hit']}|{r['passed']}|{r['turns_passed']} / "
                     f"{r['turns']}|{r['turns_passed_hit']}|{pilot.percent(r['recall'])}|{pilot.percent(r['precision'])}|")
    lines += ["", "只有主指标提高且每问均通过题数、宏精确均不下降才考虑下一步。使用未舍入分数判定。"]
    if d := report["comparison"]:
        lines += ["", f"按主指标，revised 相对 baseline 为 {d['wins']} 胜、{d['ties']} 平、{d['losses']} 负，"
                  f"净变化 {d['primary']:+d} 题。每问均通过题数变化 {d['passed']:+d} 题，"
                  f"宏召回变化 {d['recall']*100:+.2f} 个百分点，宏精确变化 {d['precision']*100:+.2f} 个百分点。"]
    lines += ["", "## 逐题交付", "", "单元格依次列出各问终态、累计命中数 / 整题参考数和去重引用数。"
              "逐问命中仅与整题参考取交集，不设每问必引清单。胜负只看主指标。", "",
              "|题号|baseline|revised|变化|新增参考|丢失参考|", "|---|---|---|---|---|---|"]
    for pair in report["pairs"]:
        cells = [pair["id"]]
        for arm in ARMS:
            r = pair.get(arm)
            cells.append(f"{' / '.join(r['statuses'])} · {r['hits']}/{r['gold']} · 引 {r['cited']}" if r else "缺失")
        cells.append({1: "胜", 0: "平", -1: "负", None: "未配齐"}[pair.get("delta")])
        cells.extend("、".join(pair.get(k, [])) or "—" for k in ("gained", "lost"))
        lines.append("|" + "|".join(cells) + "|")
    lines += ["", "## 参考条文的去向", "", "按题累计各问后去重，列出能与轨迹和观测会话核对的题目。"
              "检索、回填和交付分别计数，最后三列将交付未覆盖的参考条文分为互斥三类。打回稿不计入交付。", "",
              "|组别|核对题数|参考数|检索命中|回填命中|交付命中|未检索到|检出未回填|回填未交付|",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for arm, r in report["observed"].items():
        cells = [arm, r["audited"], r["references_total"], *r["references"].values(), *r["missing"].values()]
        lines.append("|" + "|".join(map(str, cells)) + "|")
    lines += ["", "## 用量与验收", "", "|组别|检索次数|HTTP 200 / 尝试|输入 token|输出 token|累计秒|争点打回问数|其后通过问数|",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for arm, r in report["observed"].items():
        lines.append(f"|{arm}|{r['searches']}|{r['successful']} / {r['calls']}|{r['input_tokens']}|{r['output_tokens']}|"
                     f"{r['elapsed']:.3f}|{r['gap_turns']}|{r['gap_then_pass']}|")
    lines.append("")
    for arm, r in report["observed"].items():
        lines.append(f"- {arm} 的 HTTP 记录为 {counts(r['http'])}。打回原因为 {counts(r['retries'])}。"
                     f"争点复核 {r['reviews']} 次，记录的提示为 {counts(r['findings'])}，段内关联 {r['linked']} 次。")
    obs = report["obs"]
    lines += ["", f"可读观测库共 {len(report['batches'])} 路，含 {obs['calls']} 次生成尝试，"
              f"HTTP 记录为 {counts(obs['http'])}，输入 {obs['input_tokens']}、输出 {obs['output_tokens']} token。"
              "观测用量不能直接换算账单。unknown 表示未记录状态，无法确认送达。HTTP 200 不保证交付通过。"]
    if report["errors"] or report["warnings"]:
        lines += ["", "## 异常与缺失", ""] + ["- " + msg for msg in report["errors"] + report["warnings"]]
    lines += ["", "依据为 tests/_tmp/nim-delivery-isolated-20270101 下的冻结清单、逐题记录、轨迹和 OBS.db。"
              "同名 JSON 保留文件指纹和逐问交集。只评价三项修订共同启用时在已见开发题上的表现，"
              "不合并早期筛选和四组数据，不外推至独立样本。程序通过和参考覆盖不能代替人工法律评判。", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    result = summarize(WORK, DATA)
    content = markdown(result)
    files = {REPORT.with_suffix(".md"): content.encode(), REPORT.with_suffix(".json"): (
        json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode()}
    if args.check:
        for path, raw in files.items():
            require(path.is_file() and path.read_bytes() == raw, "复算不一致或报告缺失")
        print("JSON 与 Markdown 复算一致")
    elif args.write:
        require(not any(p.exists() for p in files), "已有报告，拒绝覆盖")
        for path, raw in files.items():
            with path.open("xb") as stream:
                stream.write(raw)
            print(path)
    else:
        print(content, end="")


if __name__ == "__main__":
    main()
