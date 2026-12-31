"""Replay paragraph attribution on frozen review events. No answers are generated or rewritten."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.loop.issue_evidence import _clean, _grams, _statements
from app.loop.issue_paragraph import reconcile
from app.verify.anchor import extract_refs
from app.verify.verdict import _strip_refs
from scripts.audit_issue_delivery import LOCK, checked
from scripts.run_issue_ablation import plan
from scripts.summarize_issue_ablation import ARMS, IDS, REPORT, ROOT, WORK, require, trace_turns

REGISTRATION = ROOT / "docs/preregister/2026-12-31-段内引文归属.md"
OUT = ROOT / "reports/2026-12-31-段内引文回放.json"
INDEX = "data/local-hybrid/index/articles.jsonl"
REPORT_SHA = "731fe5e0b93a050f72b4cdaf0c18666dd1848028340c1d95f1339521adf72d81"


class Unresolved(ValueError):
    """The event remains in the denominator but cannot contribute any linked findings."""


def recover(decision, verify):
    if not decision or (decision.get("event") == "force_answer") != bool(verify.get("forced")):
        raise Unresolved("no_matching_decision")
    if decision.get("tool") != "submit_answer" or decision.get("valid") is not True:
        raise Unresolved("no_confirmed_submission")
    args = decision.get("args") or {}
    draft = args.get("answer") or args.get("answer_正文")
    if not isinstance(draft, str) or not draft.strip():
        raise Unresolved("draft_unavailable")
    draft = draft.strip()
    stripped = verify.get("stripped")
    if not isinstance(stripped, list) or not all(isinstance(s, str) and s and s in draft for s in stripped):
        raise Unresolved("stripping_unknown")
    strip_marks = [tag for tag in verify["checks"] if tag.startswith("dangling_stripped:")]
    if strip_marks != ([f"dangling_stripped:{len(stripped)}"] if stripped else []):
        raise Unresolved("stripping_count_mismatch")
    return _strip_refs(draft, stripped) if stripped else draft


def check_clauses(body, findings, corpus):
    # Match the original detector's clause numbering and its minimum uncited-source evidence.
    # All strict references are included to make the no-local-citation test conservative.
    accepted = {r.id for r in extract_refs(body) if r.id}
    statements = {idx: (claim, local) for idx, claim, local, _ in _statements(body, accepted)}
    for f in findings:
        if f["reason"] not in ("misbound", "polarity", "uncited"):
            continue
        if f.get("clause") not in statements:
            raise Unresolved("clause_not_located")
        claim, local = statements[f["clause"]]
        if local != f["cited"]:
            raise Unresolved("clause_citations_changed")
        if f["reason"] != "uncited":
            continue
        keys = f["candidates"]
        if local or len(keys) != 1 or keys[0] not in corpus:
            raise Unresolved("uncited_source_not_confirmed")
        text = _clean(corpus[keys[0]])
        bigrams = _grams(claim, 2)
        if not (_grams(claim, 6) & _grams(text, 6) and
                len(bigrams & _grams(text, 2)) / len(bigrams) >= 0.53):
            raise Unresolved("source_phrase_not_confirmed")


def actionable(findings, attempt):
    return [f for f in findings if f["reason"] != "unaddressed" or attempt == 1]


def assess_turn(events, corpus, status, turn_id):
    decision = None
    reviews = []
    for e in events:
        if e["event"] in ("decision", "force_answer"):
            decision = e
        elif e["event"] == "ref_trim":
            decision = None
        elif e["event"] == "verify":
            prior, decision = decision, None
            if "issue_review" not in e:
                continue
            findings = e["issue_review"]["findings"]
            gap = e["step"] == "issue_gap"
            require(gap == bool(actionable(findings, e["attempt"])), "发现项与原验收重试不符")
            try:
                body = recover(prior, e)
                check_clauses(body, findings, corpus)
            except Unresolved as exc:
                reviews.append(dict(seq=e["seq"], attempt=e["attempt"], gap=gap, flags=len(findings),
                                    unresolved=str(exc), unresolved_findings=findings,
                                    kept=[], linked=[], all_triggers_linked=False))
                continue
            kept, linked = reconcile(body, findings)
            require(len(linked) + len(kept) == len(findings) and all(
                f["reason"] == "uncited" and f in findings for f in linked), "核对项不守恒")
            reviews.append(dict(seq=e["seq"], attempt=e["attempt"], gap=gap, flags=len(findings),
                                body_sha=sha256(body.encode()).hexdigest(), stripped_count=len(e["stripped"]),
                                unresolved=None, kept=kept, linked=linked,
                                all_triggers_linked=bool(gap and linked and not actionable(kept, e["attempt"]))))
    return dict(turn=turn_id, status=status, reviews=reviews)


def summarize_turns(turns):
    reviews = [r for t in turns for r in t["reviews"]]
    linked = [f for r in reviews for f in r["linked"]]
    unresolved = [r for r in reviews if r["unresolved"]]
    all_linked = [t for t in turns if any(r["all_triggers_linked"] for r in t["reviews"])]
    kept = [f for r in reviews for f in r["kept"]]
    flags = sum(r["flags"] for r in reviews)
    require(flags == len(kept) + len(linked) + sum(r["flags"] for r in unresolved), "发现项总数未对齐")
    return dict(turns=len(turns), reviews=len(reviews), flags=flags, linked=len(linked), retained=len(kept),
                retained_by_reason=dict(Counter(f["reason"] for f in kept)),
                unresolved_reviews=len(unresolved), unresolved_flags=sum(r["flags"] for r in unresolved),
                unresolved_by_reason=dict(Counter(r["unresolved"] for r in unresolved)),
                gap_events=sum(r["gap"] for r in reviews),
                gap_events_all_triggers_linked=sum(r["all_triggers_linked"] for r in reviews),
                turns_with_all_triggers_linked=len(all_linked),
                give_up_turns_with_all_triggers_linked=sum(t["status"] == "give_up" for t in all_linked))


def replay():
    settings = json.loads(checked(WORK / "settings.json", LOCK))
    raw = checked(REPORT.with_suffix(".json"), REPORT_SHA)
    report = json.loads(raw)
    require(report["paired"] == 10 and not report["errors"] and report["settings_sha"] == LOCK and
            settings["ids"] == IDS == [p["id"] for p in report["pairs"]] and not (WORK / "pause").exists(),
            "需要完整的冻结试验报告")
    require(settings["flags"]["CIVIL_QA_CITATION_SELECT"] == "0" and all(
        settings["arms"][arm]["CIVIL_QA_REF_BUDGET"] == "0" and
        settings["arms"][arm]["CIVIL_QA_ANSWER_QUALITY"] == "off" for arm in ARMS),
        "核对前的稿件可能被改写")
    articles = checked(ROOT / INDEX, settings["assets"][INDEX])
    corpus = {a["id"]: a["text"] for a in map(json.loads, articles.splitlines())}
    cases: dict[str, dict] = {qid: {} for qid in IDS}
    inputs = {}
    for lane in range(1, 5):
        trace_sha = report["batches"][str(lane)]["trace_sha"]
        tr = checked(WORK / f"batch-{lane}/traces/traces.eval.jsonl", trace_sha)
        inputs[f"batch-{lane}"] = trace_sha
        stream = trace_turns(tr)
        for pos, qid, arm in plan(lane):
            row_sha = report["pairs"][pos-1][arm]["sha256"]
            record = json.loads(checked(WORK / f"pairs/{qid}-{arm}.json", row_sha))
            row = record["row"]
            require((row["id"], record["position"], record["mode"]) == (qid, pos, arm), "原始记录错位")
            turns = []
            for n, detail in enumerate(row["turn_details"], 1):
                events = next(stream, None)
                if not events:
                    raise ValueError("缺少逐问轨迹")
                require(events[0]["question"] == detail["question"], "逐问题面不符")
                final = events[-1]
                status = "pass" if detail["status"] == "passed" else detail["status"]
                require((final["event"] == "blocked" and status == "blocked") or final.get("status") == status,
                        "交付终态不符")
                turns.append(assess_turn(events, corpus, detail["status"], n))
            cases[qid][arm] = dict(row_sha=row_sha, turns=turns)
        require(next(stream, None) is None, "有额外问答轨迹")
    summary = {a: summarize_turns([t for r in cases.values() for t in r[a]["turns"]]) for a in ARMS}
    for arm, s in summary.items():
        ref = report["observed"][arm]
        require(s["turns"] == 12 and s["reviews"] == ref["reviews"] and s["flags"] == sum(ref["findings"].values())
                and s["gap_events"] == ref["retries"].get("issue_gap", 0), "与正式核查事件数量不符")
    for arm in ARMS:
        summary[arm]["give_up_cases_with_all_triggers_linked"] = sum(any(
            t["status"] == "give_up" and any(r["all_triggers_linked"] for r in t["reviews"])
            for t in case[arm]["turns"]) for case in cases.values())
    return dict(scope="原提交的规则回放。关联项是同一自然段允许范围内的同一候选条号。交付终态沿用已观测值。",
                report_sha=sha256(raw).hexdigest(), settings_sha=LOCK, traces=inputs, corpus_sha=settings["assets"][INDEX],
                rule_sha=sha256((ROOT / "app/loop/issue_paragraph.py").read_bytes()).hexdigest(),
                registration_sha=sha256(REGISTRATION.read_bytes()).hexdigest(), summary=summary, cases=cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--write", action="store_true")
    actions.add_argument("--check", action="store_true")
    args = parser.parse_args()
    report = replay()
    payload = (json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode()
    if args.write:
        with OUT.open("xb") as fp:
            fp.write(payload)
    elif args.check:
        require(OUT.is_file() and OUT.read_bytes() == payload, "与冻结回放报告不符")
        print("复算一致")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
