"""Replay the first changed acceptance decision against a fixed history. Never call a model."""
from __future__ import annotations

import argparse
from collections import Counter, deque
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import load_config
from app.corpus.parser import load_jsonl
from app.loop import focused, grounded
from app.loop.engine import Engine, _fingerprint
from app.loop.evidence import Evidence
from app.loop.protocol import Decision
from app.retrieval.hybrid import Retriever
from app.security.pii import mask
from app.verify.verdict import DISCLAIMER, VerdictResult, strip_ref_tags
from scripts.audit_issue_delivery import LOCK, checked
from scripts.replay_issue_paragraph import INDEX, REPORT_SHA
from scripts.run_issue_ablation import ROOT, WORK, plan
from scripts.summarize_issue_ablation import REPORT, require, trace_turns

REG = ROOT / "docs/preregister/2026-12-31-首次分叉交付回放.md"
EXTRA = ROOT / "docs/preregister/2026-12-31-首个可交付稿引用补充.md"
OUT = ROOT / "reports/2026-12-31-首次分叉交付回放.json"
COMPARE = ("check", "both")


def body_hash(text):
    return sha256(text.encode()).hexdigest()


def compare_turn(steps, prior_status, prior_citations, prior_hash):
    """Stop at the first different action, even if a later draft looks better."""
    if not steps:
        raise ValueError("缺少验收事件")
    result = dict(original=prior_status, original_citations=prior_citations, result=prior_status,
                  citations=prior_citations, attempt=None, change="same", history_changed=False,
                  body_sha=prior_hash)
    for step in steps:
        if step["old"] == step["new"] and step["same_feedback"]:
            continue
        if step["old"] == "retry" and step["new"] == "pass":
            change = "released" if prior_status == "give_up" else "earlier"
            result.update(change=change, attempt=step["attempt"], result="passed", citations=step["citations"],
                          body_sha=step["body_sha"], history_changed=step["body_sha"] != prior_hash)
        else:
            result.update(change="new_path", attempt=step["attempt"], result="unknown",
                          citations=[], body_sha=None, history_changed=True)
        break
    else:
        if (steps[-1]["old"] == "pass") != (prior_status == "passed"):
            raise ValueError("末次验收与交付不一致")
    return result


def summarize_scenario(cases):
    counts: Counter[str] = Counter()
    for case in cases:
        known, all_pass, cited = True, True, set()
        for index, turn in enumerate(case["turns"]):
            counts["turns"] += 1
            counts["original_passed"] += turn["original"] == "passed"
            counts["fixed_passed"] += turn["result"] == "passed"
            counts[turn["change"]] += 1
            known = known and turn["result"] != "unknown"
            if not known:
                counts["unknown"] += 1
                continue
            counts["known_passed"] += turn["result"] == "passed"
            all_pass &= turn["result"] == "passed"
            cited.update(turn["citations"])
            if turn["history_changed"] and index + 1 < len(case["turns"]):
                known = False
        certain = known and all_pass and set(case["gold"]) <= cited
        counts["primary_min"] += certain
        counts["primary_max"] += certain or (not known and all_pass)
        counts["unknown_cases"] += not known
    return dict(n=len(cases), **{k: counts[k] for k in (
        "turns", "original_passed", "fixed_passed", "released", "earlier", "new_path",
        "known_passed", "unknown", "unknown_cases", "primary_min", "primary_max")})


def delivery_metrics(cases, original):
    status_key, citation_key = ("original", "original_citations") if original else ("result", "citations")
    if not original and summarize_scenario(cases)["unknown_cases"]:
        return None
    precision, recall = Fraction(), Fraction()
    counts: Counter[str] = Counter()
    for case in cases:
        gold, turns = set(case["gold"]), case["turns"]
        cited = {key for turn in turns for key in turn[citation_key]}
        hits = len(gold & cited)
        passed = all(turn[status_key] == "passed" for turn in turns)
        require(gold and turns, "原题缺少参考或问次")
        counts["passed"] += passed
        counts["primary"] += passed and gold <= cited
        counts["passed_hit"] += passed and hits > 0
        counts["hits"] += hits
        counts["cited"] += len(cited)
        counts["gold"] += len(gold)
        precision += Fraction(hits, len(cited) or 1)
        recall += Fraction(hits, len(gold))
    return dict(counts, n=len(cases), recall=round(float(recall / len(cases)), 6),
                precision=round(float(precision / len(cases)), 6))


@dataclass
class Submission:
    decision: Decision
    base: VerdictResult
    pool: set[str]
    attempt: int
    question: str
    sent: list
    original: VerdictResult


class RecordedDriver:
    def __init__(self, events):
        self.steps = deque(e for e in events if e["event"] == "decision")

    def decide(self, messages, runtime):
        require(self.steps, "超出冻结决策")
        step = self.steps.popleft()
        require(step["turn"] == runtime.turn and not step["native_call"], "决策轮次或协议变化")
        args = deepcopy(step["args"])
        raw = json.dumps(dict(tool=step["tool"], args=args), ensure_ascii=False) if step["valid"] else step["raw_head"]
        return Decision(step["tool"], args, raw, valid=step["valid"], error=step["error"],
                        error_kind=step["error_kind"], repair_layer=step["repair_layer"],
                        passthrough=step["passthrough"])


class RecordedEngine(Engine):
    """Use the archived hit union and block order; never estimate the missing retrieval scores."""

    def __init__(self, cfg, catalog, events):
        super().__init__(cfg, retriever=catalog, driver=RecordedDriver(events))
        self.searches = deque(e for e in events if e["event"] == "search")
        self.blocks = deque(e for e in events if e["event"] == "observation")

    def _search(self, queries, state, tracer, intent=None, question="", *, preserve_first=False):
        rows = {}
        for raw in queries:
            require(self.searches, "缺失检索记录")
            saved = self.searches.popleft()
            require(raw == saved["raw_query"], "检索输入与原轨迹不符")
            state.actions += 1
            state.fingerprints.append(_fingerprint(saved["query"], saved["hits"]))
            links = {b["id"]: b["source"] for b in saved.get("linked_articles", [])}
            for key in saved["hits"]:
                art = self.retriever.get(key)
                require(art is not None, "缺失条文")
                # Scores are unused in this profile. The next step uses exact saved order.
                evidence = Evidence.from_article(art, saved["query"], state.turn, 0.0, links.get(key, "archived"))
                rows[key] = dict(id=key, text=art.text, evidence=evidence)
        return list(rows.values())

    def _observation(self, results, new_count, total, tracer=None, pool=None, question=""):
        require(self.blocks, "回填记录不足")
        saved = self.blocks.popleft()
        offered = saved["kept"] + saved["dropped"]
        rows = {r["id"]: r for r in results}
        require((new_count, total) == (saved["new"], saved["total"]) and set(offered) <= rows.keys()
                and len(set(offered)) == len(offered), "回填轨迹不符")
        ordered = [rows[k] for k in offered]
        return super()._observation(ordered, new_count, total, tracer, pool, question)


def compare_events(events, reproduced):
    for kind, fields in (
        ("decision", ("turn", "tool", "valid", "args", "error_kind")),
        ("observation", ("new", "total", "kept", "dropped")),
        ("verify", ("attempt", "status", "step", "checks", "citations", "stripped", "omitted_basis",
                    "issue_review", "missing_number_count", "money_number_count", "fact_number_count",
                    "source_number_count")),
        ("final", ("status", "rounds", "citations")),
    ):
        saved = [e for e in events if e["event"] == kind]
        actual = [e for e in reproduced if e["event"] == kind]
        require(len(saved) == len(actual), f"{kind} 事件数量差异")
        for left, right in zip(saved, actual, strict=True):
            for key in fields:
                require(left.get(key) == right.get(key), f"{kind} 事件的 {key} 不符")


def replay_original(cfg, catalog, events, history, detail):
    original_review = grounded.review
    submissions: list[Submission] = []
    reproduced: list[dict] = []

    def capture(decision, verdict, evidence_ids, attempt, *, question, sent):
        base = deepcopy(verdict)
        original_review(decision, verdict, evidence_ids, attempt, question=question, sent=sent)
        submissions.append(Submission(decision, base, evidence_ids.copy(), attempt, question,
                                      list(sent), deepcopy(verdict)))

    engine = RecordedEngine(cfg, catalog, events)
    with patch.object(grounded, "review", capture):
        response = engine.run(detail["question"], history=history, trace_source="eval", trace_kind="eval",
                              on_event=reproduced.append)
    require(not engine.driver.steps and not engine.searches and not engine.blocks, "未消费全部原始记录")
    compare_events(events, reproduced)
    require(response.status == detail["status"] and mask(response.answer)[0] == detail["answer"] and
            [c.article_id for c in response.citations] == detail["citations"], "原始交付文本或状态不符")
    return submissions, response


def revised(sub, mixed):
    old = sub.original
    candidate = deepcopy(sub.base)
    with patch.dict(os.environ, CIVIL_QA_ISSUE_PARAGRAPH="1", CIVIL_QA_ISSUE_MIXED=str(int(mixed))):
        grounded.review(sub.decision, candidate, sub.pool, sub.attempt, question=sub.question, sent=sub.sent)
        same = True
        if old.status == candidate.status == "retry":
            same = (old.step == candidate.step and
                    focused.answer_feedback(old, 6, can_search=True) ==
                    focused.answer_feedback(candidate, 6, can_search=True))
    body = candidate.answer
    if candidate.passed and body and DISCLAIMER not in body:
        body = body.rstrip() + "\n\n> " + DISCLAIMER
    return dict(attempt=sub.attempt, old=old.status, new=candidate.status, same_feedback=same,
                citations=[c.article_id for c in candidate.citations], body_sha=body_hash(body))


def verify_termination(cfg, catalog, events, history, detail, result, mixed):
    """Replay the complete engine up to the predicted stop, using only the original prefix."""
    if result["result"] == "unknown":
        return
    observed: list[dict] = []
    with patch.dict(os.environ, CIVIL_QA_ISSUE_PARAGRAPH="1", CIVIL_QA_ISSUE_MIXED=str(int(mixed))):
        engine = RecordedEngine(cfg, catalog, events)
        response = engine.run(detail["question"], history=history, trace_source="eval", trace_kind="eval",
                              on_event=observed.append)
    require(response.status == result["result"] and body_hash(response.answer) == result["body_sha"]
            and [c.article_id for c in response.citations] == result["citations"], "引擎终态与首个变更不符")
    if result["attempt"] is not None:
        sent = [e for e in observed if e["event"] == "verify"]
        require(sent[-1]["attempt"] == result["attempt"] and sent[-1]["status"] == "pass",
                "引擎未在首个可交付稿终止")
    else:
        require(not engine.driver.steps, "原终态路径未消费完毕")


def read_turns(meta, report, cfg, catalog):
    original = []
    counts: Counter[str] = Counter()
    for lane in range(1, 5):
        traces = trace_turns(checked(WORK / f"batch-{lane}/traces/traces.eval.jsonl",
                                    report["batches"][str(lane)]["trace_sha"]))
        for pos, qid, mode in plan(lane):
            pair = report["pairs"][pos - 1]
            record = json.loads(checked(WORK / f"pairs/{qid}-{mode}.json", pair[mode]["sha256"]))
            row = record["row"]
            require((row["id"], record["mode"], pair["id"]) == (qid, mode, qid), "批次错位")
            history: list[dict] = []
            turns = []
            with patch.dict(os.environ, meta["arms"][mode]):
                for detail in row["turn_details"]:
                    events = next(traces, None)
                    if not events or events[0]["question"] != detail["question"]:
                        raise ValueError("原始用户轮错位")
                    require(not any(e["event"] == "force_answer" or e.get("forced") for e in events),
                            "此冻结批次的回放只支持常规提交")
                    counts.update(e["event"] for e in events)
                    subs, response = replay_original(cfg, catalog, events, history, detail)
                    turns.append((subs, detail, body_hash(response.answer), events, list(history)))
                    history.extend([dict(role="user", content=detail["question"]),
                                    dict(role="assistant", content=strip_ref_tags(response.answer))])
            original.append((qid, mode, row["gold"], turns))
        require(next(traces, None) is None, "多余用户轮")
    expected = {"start": 48, "decision": 158, "observation": 52, "search": 292, "verify": 105, "final": 48}
    require(len(original) == 40 and all(counts[k] == n for k, n in expected.items()), "分母变化")
    return original, counts


def evaluate():
    meta = json.loads(checked(WORK / "settings.json", LOCK))
    report = json.loads(checked(REPORT.with_suffix(".json"), REPORT_SHA))
    checked(ROOT / "config.yaml", meta["config_sha"])
    checked(ROOT / INDEX, meta["assets"][INDEX])
    bm25 = str(Path(INDEX).with_name("bm25.pkl").as_posix())
    checked(ROOT / bm25, meta["assets"][bm25])
    require(not report["errors"] and report["settings_sha"] == LOCK, "原报告未核齐")
    isolated = {k: v for k, v in os.environ.items() if not k.startswith("CIVIL_QA_")}
    isolated.update(CIVIL_QA_OFFLINE="1", CIVIL_QA_PROVIDER="fake", CIVIL_QA_OBS="0", CIVIL_QA_GUARD="0",
                    CIVIL_QA_FAIR="1", CIVIL_QA_BALANCED_SEARCH="1", CIVIL_QA_ISSUE_PARAGRAPH="0",
                    CIVIL_QA_ISSUE_MIXED="0", CIVIL_QA_PROMPT="v5")
    with (TemporaryDirectory(dir=ROOT / "tests/_tmp") as folder,
          patch.dict(os.environ, isolated, clear=True), patch("app.config._load_dotenv"),
          patch("socket.socket.connect", side_effect=RuntimeError("离线回放"))):
        os.environ["CIVIL_QA_TRACE_DIR"] = folder
        cfg = load_config()
        require(cfg.verify.max_refs == cfg.verify.max_citations == meta["max_refs"]
                and cfg.loop.verify_max_retries == meta["verify_retries"]
                and cfg.loop.max_turns == meta["max_turns"], "验收或循环参数变化")
        cfg.corpus.index_dir = (ROOT / INDEX).parent
        catalog = Retriever(cfg, articles=load_jsonl(ROOT / INDEX))
        original, counts = read_turns(meta, report, cfg, catalog)
        scenarios = {}
        for mixed in (False, True):
            by_arm: dict[str, list[dict]] = {arm: [] for arm in COMPARE}
            for qid, mode, gold, turns in original:
                if mode not in COMPARE:
                    continue
                decisions = []
                with patch.dict(os.environ, meta["arms"][mode]):
                    for subs, detail, prior, events, history in turns:
                        steps = []
                        for sub in subs:
                            step = revised(sub, mixed)
                            steps.append(step)
                            if step["new"] != step["old"] or not step["same_feedback"]:
                                break
                        decision = compare_turn(steps, detail["status"], detail["citations"], prior)
                        verify_termination(cfg, catalog, events, history, detail, decision, mixed)
                        decisions.append(decision)
                by_arm[mode].append(dict(id=qid, gold=gold, turns=decisions))
            metrics = {}
            for arm, rows in by_arm.items():
                before = delivery_metrics(rows, original=True)
                require(all(before[k] == report["observed"][arm][k] for k in
                            ("passed", "primary", "passed_hit", "recall", "precision")), "原始引用指标未对齐")
                metrics[arm] = dict(observed=before, replay=delivery_metrics(rows, original=False))
            scenarios["mixed" if mixed else "paragraph"] = dict(
                cases=by_arm, summary={arm: summarize_scenario(rows) for arm, rows in by_arm.items()}, metrics=metrics)
    code = sha256()
    for path in sorted((ROOT / "app").rglob("*.py")):
        code.update(path.relative_to(ROOT).as_posix().encode())
        code.update(path.read_bytes())
    return dict(settings_sha=LOCK, report_sha=REPORT_SHA, registration_sha=sha256(REG.read_bytes()).hexdigest(),
                replay_app_sha=code.hexdigest(), runner_sha=sha256(Path(__file__).read_bytes()).hexdigest(),
                extra_sha=sha256(EXTRA.read_bytes()).hexdigest(), events=counts, scenarios=scenarios)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--write", action="store_true")
    action.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = evaluate()
    payload = (json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    if args.check:
        require(OUT.read_bytes() == payload, "复算结果不符")
    elif args.write:
        with OUT.open("xb") as stream:
            stream.write(payload)
    print(result["events"])
    print({name: data["summary"] for name, data in result["scenarios"].items()})


if __name__ == "__main__":
    main()
