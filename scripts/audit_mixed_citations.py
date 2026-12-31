"""Offline comparison on pinned drafts, joint-source controls and delivered, cited answers."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.loop import issue_evidence
from app.verify.anchor import extract_refs
from scripts import issue_attribution_probes as probes
from scripts.issue_attribution_probes import checked
from scripts.run_issue_ablation import IDS, MODES, ROOT, WORK
from scripts.summarize_issue_ablation import REPORT, require

REG = ROOT / "docs/preregister/2026-12-31-同句并引核对.md"
OUTPUT = ROOT / "reports/2026-12-31-同句并引核对.json"
CORRECTION = ROOT / "docs/preregister/2026-12-31-并引连续汉字勘误.md"
REVISED = ROOT / "reports/2026-12-31-并引连续汉字勘误.json"
FIRST_SHA = "178df216f5557fc0d15e5e7021d93c422d359c188904ce0427c9fb3b8dc6def1"
INPUTS = {
    REG: "d32bfb78daf4c70e87b4aa25a723a7c0bedd82cc3ce8767105dfa2ccdf2fd13e",
    probes.INDEX: "8ecbc854ed92cb8b0ba235d4b47dc1841fe014077cae5ec58dd16ce88894bc7b",
    probes.OUTPUT: "a4dfe8e0e9c1ba59ad8fab4ef70ec59504c1b9fbbde1b83d0b024b92b59393dc",
    REPORT.with_suffix(".json"): "731fe5e0b93a050f72b4cdaf0c18666dd1848028340c1d95f1339521adf72d81",
}


def joint_draft(key, other, docs):
    first, second = probes.excerpt(docs[key]), probes.excerpt(docs[other])
    if not first or not second or key == other:
        raise ValueError("双来源控制需要两个有原句的不同来源")
    return f"依{key.replace('#', '')}与{other.replace('#', '')}，{first}，{second}。"


def probe_summary(rows):
    reasons = Counter(reason for row in rows for reason in row["observed"]["reasons"])
    return dict(n=len(rows), rejected=sum(r["observed"]["rejected"] for r in rows),
                expected_match=sum(r["observed"]["rejected"] == r["expected_review"] for r in rows),
                reasons=dict(reasons))


def controlled(previous, corpus):
    records, controls = [], []
    for case in previous["cases"]:
        key, other = case["source"], case["other"]
        docs = {k: corpus[k] for k in (key, other)}
        draft = case["draft"]
        old = case["observed"]["段内"]
        # Only the mixed check may differ between the two runs on the same text.
        if probes.observe(draft, docs, ("1", "1"), mixed=False) != old:
            raise ValueError("旧段内检查输出变化")
        observed = probes.observe(draft, docs, ("1", "1"), mixed=True)
        records.append(dict(source=key, other=other, name=case["name"], expected_review=case["expected_review"],
                            draft_sha=sha256(draft.encode()).hexdigest(), paragraph=old, observed=observed))
        if case["name"] == "并引干扰":
            first, second = probes.excerpt(docs[key]), probes.excerpt(docs[other])
            require(first and second and first in draft and second in draft, "控制文本与冻结来源不符")
            body = joint_draft(key, other, docs)
            controls.append(dict(source=key, other=other, expected_review=False, draft=body,
                                 observed=probes.observe(body, docs, ("1", "1"), mixed=True)))
    names = previous["summary"]["段内"].keys()
    summary = {name: probe_summary([r for r in records if r["name"] == name]) for name in names}
    require(len(records) == 102 and len(controls) == len({r["source"] for r in controls}) == 17
            and len(summary) == 6 and all(s["n"] == 17 for s in summary.values()), "探针不完整")
    return dict(summary=summary, paragraph=previous["summary"]["段内"], total=probe_summary(records),
                controls=probe_summary(controls), cases=records, control_cases=controls)


def multiple_count(answer, accepted):
    """A sentence counts once if at least two distinct delivered IDs occur within it."""
    sentences = re.split(r"[。！？!?；;\n]+", answer)
    return sum(len({r.id for r in extract_refs(line)} & accepted) >= 2 for line in sentences)


def turn_summary(detail, corpus):
    accepted = set(detail["citations"])
    if detail["status"] != "passed" or not accepted:
        return dict(included=False, status=detail["status"], has_multiple=None, flagged=None)
    if not accepted <= corpus.keys():
        raise ValueError("交付引文未能对应冻结语料")
    docs = {k: corpus[k] for k in sorted(accepted)}
    count = multiple_count(detail["answer"], accepted)
    findings = issue_evidence.mixed_findings(detail["answer"], docs, accepted)
    require(all(f["reason"] == "mixed_weak" for f in findings) and (count or not findings), "并引提示与交付不符")
    return dict(included=True, status=detail["status"], has_multiple=bool(count), multiple_sentences=count,
                flagged=bool(findings), flags=len(findings))


def delivered(report, corpus):
    require(not report["errors"] and [r["id"] for r in report["pairs"]] == IDS, "四组输入不完整")
    rows = []
    for pair in report["pairs"]:
        qid = pair["id"]
        for arm in MODES:
            path = WORK / f"pairs/{qid}-{arm}.json"
            record = json.loads(checked(path, pair[arm]["sha256"]))
            require((record["row"]["id"], record["mode"]) == (qid, arm), "题组不符")
            details = record["row"]["turn_details"]
            require([d["status"] for d in details] == pair[arm]["statuses"], "状态不符")
            for index, detail in enumerate(details, 1):
                rows.append(dict(id=qid, mode=arm, turn=index, **turn_summary(detail, corpus)))
    summary = {}
    for group in (*MODES, "all"):
        members = [r for r in rows if group == "all" or r["mode"] == group]
        require(len(members) == (48 if group == "all" else 12), "交付问数不符")
        included = [r for r in members if r["included"]]
        summary[group] = dict(turns=len(members), included=len(included),
                              multiple=sum(r["has_multiple"] for r in included),
                              flagged=sum(r["flagged"] for r in included))
    return dict(summary=summary, records=rows)


def audit():
    files = {p: checked(p, expected) for p, expected in INPUTS.items()}
    corpus = {a["id"]: a["text"] for a in map(json.loads, files[probes.INDEX].splitlines())}
    return dict(inputs={p.relative_to(ROOT).as_posix(): s for p, s in INPUTS.items()},
                controlled=controlled(json.loads(files[probes.OUTPUT]), corpus),
                delivered=delivered(json.loads(files[REPORT.with_suffix(".json")]), corpus),
                scope="构造、控制与实际交付分别统计。实际分母为各问程序通过且有引文的交付，"
                      "并引取同句中至少两条不同的已交付引用。规则提示须经专业评阅。")


def first_windows(text):
    """Reproduce the initial, punctuation-insensitive comparison only in this offline audit."""
    return issue_evidence._grams(issue_evidence._clean(text), 4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    parser.add_argument("--literal", action="store_true", help="另行核查连续汉字边界勘误")
    args = parser.parse_args()
    if args.literal:
        checked(OUTPUT, FIRST_SHA)
        result = audit()
        result["first_sha"] = FIRST_SHA
        result["correction_sha"] = sha256(CORRECTION.read_bytes()).hexdigest()
        output = REVISED
    else:
        with patch.object(issue_evidence, "_literal_windows", first_windows):
            result = audit()
        output = OUTPUT
    payload = (json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    if args.write:
        with output.open("xb") as fp:
            fp.write(payload)
    if args.check:
        require(output.read_bytes() == payload, "报告与复算不符")
        print("复算一致")
    print(json.dumps({k: result["controlled"][k] for k in ("summary", "total", "controls")}, ensure_ascii=False))
    print(json.dumps(result["delivered"]["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
