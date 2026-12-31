"""Replay only the candidate list on the sealed fourth-round observation blocks."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from statistics import mean
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.replay_grounded_diagnostics import (
    HASHES, PUB, ROOT, archived, checked, iter_verified_turns, require,
)

REPORT = ROOT / "reports/2026-12-31-同预算候选排序.json"
INDEX = "data/local-hybrid/index/articles.jsonl"
CHAIN = "证据链.json"


def compare_block(question, kept, corpus):
    from app.loop.grounded_evidence import shortlist

    require(len(set(kept)) == len(kept) and all(k in corpus for k in kept), "可见依据缺失或重复")
    texts = {key: corpus[key] for key in kept}
    old = shortlist(question, texts, ranked=False)
    new = shortlist(question, texts, ranked=True)
    require(len(old) == len(new) <= 6 and set(old + new) <= texts.keys(), "预算或可见性改变")
    return old, new


def score(rows, field):
    pairs = [(set(r["gold"]), set(r[field])) for r in rows if r["gold"]]
    return dict(
        n=len(pairs),
        hit=sum(bool(g & p) for g, p in pairs),
        full=sum(g <= p for g, p in pairs),
        recall=mean(len(g & p) / len(g) for g, p in pairs),
        precision=mean(len(g & p) / len(p) if p else 0 for g, p in pairs),
    )


def summarize(rows):
    before, after = score(rows, "baseline"), score(rows, "ranked")
    require(len(rows) == 100 and before["n"] == after["n"] == 88, "题目数量变化")
    delta = [r["delta_hits"] for r in rows if r["gold"]]
    return dict(
        baseline=before, ranked=after,
        wins=sum(d > 0 for d in delta), ties=delta.count(0), losses=sum(d < 0 for d in delta),
        blocks=sum(len(r["budgets"]) for r in rows),
        slots_per_arm=sum(sum(r["budgets"]) for r in rows),
        meets_criteria=(after["recall"] > before["recall"] and after["precision"] > before["precision"]
                        and after["full"] >= before["full"]),
    )


def replay():
    inputs = archived("第四轮原始结果指纹.json")
    index_sha = archived("逐题结果.json")["settings"]["assets"][INDEX]
    chain_sha = inputs[(PUB / CHAIN).relative_to(ROOT).as_posix()]
    chain = json.loads(checked(PUB / CHAIN, chain_sha))
    articles = list(map(json.loads, checked(ROOT / INDEX, index_sha).splitlines()))
    corpus = {a["id"]: a["text"] for a in articles}
    require(len(corpus) == len(articles) == 3154, "库内条数异常")
    by_case = {}
    audit = {}
    for qid, mode, index, events in iter_verified_turns(audit=audit):
        blocks = by_case.setdefault((qid, mode), {})
        require(index not in blocks, "重复用户轮")
        # Inputs to both selectors exclude all labels, previous submissions and delivered citations.
        blocks[index] = [
            (e["kept"], *compare_block(events[0]["question"], e["kept"], corpus))
            for e in events if e["event"] == "observation"
        ]

    rows = {"loop": [], "pipeline": []}
    for entry in chain["records"]:
        mode, qid = entry["mode"], entry["id"]
        turns = by_case.pop((qid, mode))
        require(set(turns) == set(range(1, entry["turns"] + 1)), "用户轮不全")
        blocks = [block for index in sorted(turns) for block in turns[index]]
        require({k for kept, _, _ in blocks for k in kept} == set(entry["kept"]), "可见集合不符")
        old = {k for _, ids, _ in blocks for k in ids}
        new = {k for _, _, ids in blocks for k in ids}
        gold = set(entry["gold"])
        rows[mode].append(dict(
            id=qid, gold=sorted(gold), budgets=[len(ids) for _, ids, _ in blocks],
            baseline=sorted(old), ranked=sorted(new), delta_hits=len(new & gold) - len(old & gold),
            gained=sorted((new - old) & gold), lost=sorted((old - new) & gold),
        ))
    require(not by_case, "轨迹中有未对齐题目")
    return dict(
        inputs={**{k: v for k, v in HASHES.items() if k != "金额专项复核.json"}, INDEX: index_sha, CHAIN: chain_sha},
        audit=audit, scope="按题合并候选清单，空集精确率计零。未重跑检索或模型，不代表最终引文或法律正确性。",
        summary={m: summarize(v) for m, v in rows.items()}, cases=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()
    env = {k: v for k, v in os.environ.items() if not k.startswith("CIVIL_QA_")}
    env.update(CIVIL_QA_OFFLINE="1", CIVIL_QA_PROVIDER="fake", CIVIL_QA_OBS="0", CIVIL_QA_GUARD="0")
    with patch.dict(os.environ, env, clear=True):
        result = replay()
    payload = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf8")
    if args.write:
        with REPORT.open("xb") as fp:
            fp.write(payload)
    if args.check:
        require(REPORT.read_bytes() == payload, "复算与已有报告不符")
        print("复算一致")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
