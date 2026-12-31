"""Exploratory per-turn delivery audit of the completed four-arm development run."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.run_issue_ablation import plan
from scripts.summarize_issue_ablation import ARMS, DATA, IDS, REPORT, ROOT, WORK, require, trace_turns

OUT = ROOT / "reports/2026-12-31-争点交付轨迹.json"
LOCK = "66dd989da0ff776818116a357ddbe3e09e673943ba37c22ada80cec0d68988f0"
STAGES = ("retrieved", "kept", "cited")


def checked(path, expected):
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == expected, "输入指纹不符")
    return raw


def observations(path):
    """Use OBS trace IDs to bind generation attempts to individual sessions before merging."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(r, calls=[]) for r in db.execute(
            "SELECT id,session_id,status,citations FROM obs_traces ORDER BY rowid")]
        by_id = {r["id"]: r for r in rows}
        require(len({r["session_id"] for r in rows}) == len(rows), "观测会话重复")
        for span in db.execute(
                "SELECT trace_id,model,status_code,input_tokens,output_tokens,latency_ms "
                "FROM obs_spans WHERE type='generation' ORDER BY rowid"):
            call = dict(span)
            parent = call.pop("trace_id")
            require(parent in by_id, "生成调用缺少观测会话")
            by_id[parent]["calls"].append(call)
    return iter(rows)


def turn_evidence(detail, turn, events, obs):
    require(events and events[0]["question"] == detail["question"], "逐问轨迹不符")
    status = detail["status"]
    final = events[-1]
    terminal = "blocked" if final["event"] == "blocked" else final["status"]
    require(terminal == ("pass" if status == "passed" else status) and turn["status"] == status,
            "交付终态不符")
    refs = detail["citations"]
    require(refs == turn["cited"] == final.get("citations", []) and
            (status == "passed" or not refs), "非交付引用或引文错位")
    require(obs and obs["session_id"] == events[0]["session"] and obs["status"] == status
            and obs["citations"] == len(refs), "观测会话或终态不符")
    retrieved: set[str] = set()
    kept: set[str] = set()
    block: set[str] = set()
    searches = 0
    for event in events:
        if event["event"] == "search":
            searches += 1
            block.update(event["hits"])
            retrieved.update(event["hits"])
        elif event["event"] == "observation":
            require(set(event["kept"]) <= block, "当块检索中找不到回填依据")
            kept.update(event["kept"])
            block.clear()
    require(set(refs) <= retrieved, "当问检索中找不到交付依据")
    require(searches == turn["searches"], "检索次数不符")
    retries: Counter[str] = Counter()
    reviews = (e for e in events if e["event"] == "verify")
    for event, saved in zip(reviews, turn["verifications"], strict=True):
        require(all(event[k] == saved[k] for k in ("attempt", "status", "step", "checks", "citations")),
                "验收事件不符")
        if event["status"] == "retry":
            require(event["step"].isidentifier(), "打回原因异常")
            retries[event["step"]] += 1
    return dict(retrieved=retrieved, kept=kept, cited=set(refs), status=status, retries=dict(retries))


def assess(record, traces, observations):
    row = record["row"]
    gold = set(row["gold"])
    stages: dict[str, set[str]] = {s: set() for s in STAGES}
    turns, calls = [], []
    for detail, turn in zip(row["turn_details"], record["turns"], strict=True):
        obs = next(observations, None)
        if obs is None:
            raise ValueError("缺少逐问观测")
        result = turn_evidence(detail, turn, next(traces, None), obs)
        calls.extend(obs["calls"])
        for key in STAGES:
            stages[key].update(result[key])
        # The references are question-level. These intersections are not per-turn gold labels.
        turns.append(dict(status=result["status"], retries=result["retries"],
                          hits={s: sorted(result[s] & gold) for s in STAGES},
                          cited=len(result["cited"]), calls=len(obs["calls"]),
                          non_200=sum(c["status_code"] != 200 for c in obs["calls"])))
    require(calls == record["calls"], "分问调用与题组不符")
    passed = all(t["status"] == "passed" for t in turns)
    require(turns and turns[-1]["status"] == row["status"] and passed is row["all_turns_passed"]
            and stages["cited"] == set(row["citations"]), "题级汇总不符")
    missing = gold - stages["cited"]
    return dict(gold=len(gold), turns=turns, passed=passed, primary=passed and not missing,
                hits={s: sorted(stages[s] & gold) for s in STAGES},
                missing=dict(not_retrieved=sorted(missing - stages["retrieved"]),
                             not_kept=sorted(missing & (stages["retrieved"] - stages["kept"])),
                             kept_unused=sorted(missing & stages["kept"])))


def totals(rows):
    turns = [t for row in rows for t in row["turns"]]
    return dict(gold=sum(row["gold"] for row in rows), turns=len(turns),
                turns_passed=sum(t["status"] == "passed" for t in turns),
                passed=sum(r["passed"] for r in rows), primary=sum(r["primary"] for r in rows),
                calls=sum(t["calls"] for t in turns), non_200=sum(t["non_200"] for t in turns),
                references={s: sum(len(r["hits"][s]) for r in rows) for s in STAGES},
                complete={s: sum(len(r["hits"][s]) == r["gold"] for r in rows) for s in STAGES},
                missing={s: sum(len(r["missing"][s]) for r in rows) for s in rows[0]["missing"]})


def compare(baseline, current):
    before, after = set(baseline["hits"]["cited"]), set(current["hits"]["cited"])
    return dict(gained=sorted(after - before), lost=sorted(before - after), delta_hits=len(after)-len(before),
                delta_primary=int(current["primary"])-int(baseline["primary"]))


def audit():
    meta = json.loads(checked(WORK / "settings.json", LOCK))
    report_raw = REPORT.with_suffix(".json").read_bytes()
    report = json.loads(report_raw)
    require(report["settings_sha"] == LOCK and not report["errors"] and report["paired"] == 10
            and not (WORK / "pause").exists(), "请先保存完整四组主报告")
    pool = {q["id"]: q for q in map(json.loads, checked(DATA, meta["data_sha"]).splitlines())}
    require(meta["ids"] == IDS == [r["id"] for r in report["pairs"]], "题序不符")
    cases: dict[str, dict] = {i: {} for i in IDS}
    for lane in range(1, 5):
        folder = WORK / f"batch-{lane}"
        trace = checked(folder / "traces/traces.eval.jsonl", report["batches"][str(lane)]["trace_sha"])
        traces = trace_turns(trace)
        obs = observations(folder / "OBS.db")
        for pos, qid, mode in plan(lane):
            ref, item = report["pairs"][pos-1][mode], pool[qid]
            record = json.loads(checked(WORK / f"pairs/{qid}-{mode}.json", ref["sha256"]))
            row = record["row"]
            require((record["position"], row["id"], record["mode"]) == (pos, qid, mode)
                    and set(row["gold"]) == set(item["gold_articles"])
                    and [t["question"] for t in row["turn_details"]] == (item.get("turns") or [item["question"]]),
                    "原题、组别或参考集合不符")
            result = assess(record, traces, obs)
            require(set(ref["missing"]) == set(row["gold"]) - set(result["hits"]["cited"])
                    and ref["primary"] == result["primary"], "逐题核对与主报告不符")
            cases[qid][mode] = result
        require(next(traces, None) is None and next(obs, None) is None, "存在额外轨迹或观测")
    summary = {arm: totals([r[arm] for r in cases.values()]) for arm in ARMS}
    for arm, totals_arm in summary.items():
        require(totals_arm["gold"] == 28 and totals_arm["turns"] == 12 and
                all(totals_arm[k] == report["observed"][arm][k] for k in ("primary", "passed", "turns_passed", "calls")),
                "汇总与主报告不符")
    changes = {qid: {arm: compare(r["baseline"], r[arm]) for arm in ARMS[1:]} for qid, r in cases.items()}
    return dict(scope="开发题探索性核对。逐问交付与该题参考集合取交集，按题去重后合计，不推定每问必引全部参考。",
                settings_sha=LOCK, report_sha=sha256(report_raw).hexdigest(),
                summary=summary, cases=cases, versus_baseline=changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--write", action="store_true")
    action.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = audit()
    raw = (json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    if args.write:
        with OUT.open("xb") as stream:
            stream.write(raw)
    elif args.check:
        require(raw == OUT.read_bytes(), "审计结果不一致")
        print("复算一致")
    print(json.dumps(result["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
