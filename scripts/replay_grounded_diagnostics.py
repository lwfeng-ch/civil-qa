"""第四轮离线诊断。默认只打印摘要，--write 仅新建，--check 逐字节比对。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))
PUB = ROOT / "论文/写作准备/复核证据/第四轮100对"
FORMAL = ROOT / "tests/_tmp/grounded-20261228/formal"
OUTPUT = ROOT / "reports/2026-12-31-第四轮离线诊断.json"
HASHES = {
    "金额专项复核.json": "cffc1a5d321f50c2b9ccb48c8dd7e8c79078f181bd8bbcf9de3b4701443d9817",
    "逐题结果.json": "5bf143bfdab4a1a49277e7f253df42b0d6d4f46b68840b100b125c873757e69c",
    "第四轮原始结果指纹.json": "19a408ce85a80280a79aa4947c2d69b6ae31ef396dd313ee3bb088675e2948bf",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checked(file, expected):
    raw = file.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected, f"输入指纹不符 {file.name}")
    return raw


class Articles(dict):
    def exists(self, law, no):
        return f"《{law.strip().strip('《》')}》#第{no}条" in self


def money_report(data):
    from app.config import VerifyConfig
    from app.corpus.parser import Article
    from app.verify.grounded_money import guidance
    from app.verify.verdict import Verifier

    source = data["source"]
    raw = checked(ROOT / "data/local-hybrid/index/articles.jsonl", source["index_sha"])
    articles = Articles((r["id"], Article.from_dict(r)) for r in map(json.loads, raw.splitlines())
                        if r["id"] in source["articles"])
    require({k: hashlib.sha256(a.text.encode()).hexdigest() for k, a in articles.items()} == source["articles"],
            "金额诊断条文不一致")
    config = VerifyConfig()
    require(config.max_refs == config.max_citations == 6 and config.number_anchor, "验收配置变化")
    verifier = Verifier(articles, config)

    def evaluate(row):
        ids, question = set(row["evidence"]), row["question"]
        if "expected_guidance" in row:
            output = guidance(question, {k: articles[k].text for k in ids})
            return {"status": "generated" if output else "abstained", "match": output == row["expected_guidance"]}
        result = verifier.verify(row["draft"], ids, True, question)
        matched = result.passed == row["expected_pass"]
        if row["expected_pass"]:
            matched &= result.money_number_count > 0 and {c.article_id for c in result.citations} == ids
            matched &= result.answer == row["draft"]
        return {"status": result.status, "match": matched, "money_number_count": result.money_number_count,
                "checks": result.checks}

    records = data["records"]
    require(len(records) == len({r["case"] for r in records}) == 35, "专项样本不完整")
    reports = {}
    for name, fmt, conflict in (("baseline", "0", "0"), ("format", "1", "0"), ("conflict", "0", "1"),
                                ("compatibility", "1", "1")):
        with patch.dict(os.environ, CIVIL_QA_MONEY_FORMAT=fmt, CIVIL_QA_MONEY_CONFLICT=conflict):
            rows = {r["case"]: evaluate(r) for r in records}
        if name == "baseline":
            for r in records:
                result = rows[r["case"]]
                require(result["match"] == r["meets_expectation"]
                        and result["status"] == r.get("actual_status", "abstained")
                        and result.get("money_number_count") == r.get("money_number_count")
                        and result.get("checks") == r.get("checks"), "全关未复现冻结案例 " + r["case"])
        baseline = reports.get("baseline", {}).get("cases", rows)
        reports[name] = dict(matched=sum(r["match"] for r in rows.values()),
                             changed=[k for k in rows if rows[k] != baseline[k]],
                             missed=[k for k in rows if not rows[k]["match"]], cases=rows)
    return reports


def sessions(raw):
    """Only the trailing session of an interrupted batch may be incomplete."""
    events = []
    for event in map(json.loads, raw.splitlines()):
        require(event["source"] == "eval" and event["seq"] == len(events) + 1
                and (event["event"] == "start") == (not events)
                and (not events or event["session"] == events[0]["session"]), "轨迹序列不连续")
        events.append(event)
        if event["event"] in ("final", "blocked"):
            yield events, True
            events = []
    if events:
        yield events, False


def next_outcome(later):
    """Classify the immediate historical retry, never a subsequent recovery."""
    decision = next((i for i, e in enumerate(later) if e["event"] == "decision"), None)
    if decision is None:
        return "terminal"
    for e in later[decision + 1:]:
        if e["event"] == "decision":
            break
        if e["event"] == "decision_transport_error":
            return "transport_error"
        if e["event"] == "verify":
            if "empty_answer" in e["checks"]:
                return "empty_again"
            return e["status"]
    return "unverified"


def retry_events(events):
    from app.loop import focused
    from app.loop.protocol import Decision
    from app.verify.verdict import VerdictResult

    for i, event in enumerate(events):
        if event["event"] != "verify":
            continue
        prev = events[i - 1]
        require(i and prev["event"] == "decision" and prev["valid"] and prev["tool"] == "submit_answer",
                "验收与提交不对应")
        if event["status"] != "retry":
            continue
        args = prev["args"]
        empty = "empty_answer" in event["checks"]
        # Pipeline 没有记 step，只据 empty_answer 还原目标分支。其余用占位输入检测开关差异。
        step = event.get("step", "empty" if empty else "")
        basis = args.get("basis")
        target = (empty and set(args) - {"_prompt_tokens", "_completion_tokens"} == {"basis"}
                  and isinstance(basis, list) and all(isinstance(b, str) and b.strip() for b in basis))
        outcome = next_outcome(events[i + 1:])
        continued = outcome != "terminal"
        changed = explicit = False
        if continued:
            frames = []
            for switch in ("0", "1"):
                with patch.dict(os.environ, CIVIL_QA_BASIS_RETRY=switch):
                    frame = []
                    decision = Decision("submit_answer", args.copy())
                    verdict = VerdictResult("retry", step=step, checks=event["checks"])
                    focused.stage_retry(frame, decision, verdict, "固定反馈占位")
                    frames.append(frame)
            changed = frames[0] != frames[1]
            explicit = all(token in frames[1][-1]["content"] for token in ("args.answer", "args.basis"))
        yield dict(attempt=event["attempt"], empty=empty, target=target, continued=continued,
                   next_outcome=outcome, changed=changed, explicit=explicit)


def validate_turn(events, turn):
    last = events[-1]
    status = "blocked" if last["event"] == "blocked" else last["status"]
    require(("passed" if status == "pass" else status) == turn["status"]
            and set(last.get("citations", [])) == set(turn["cited"]), "末状态或引文不一致")
    require(turn["actions"] == [e["tool"] for e in events if e["event"] == "decision"], "动作不一致")
    actual = [e for e in events if e["event"] == "verify"]
    require(len(actual) <= 4, "验收超预算")
    for saved, event in zip(turn["verifications"], actual, strict=True):
        require(all(event[k] == value for k, value in saved.items()), "验收与归档不一致")


def archived(name):
    return json.loads(checked(PUB / name, HASHES[name]))


def iter_verified_turns(*, audit=None):
    """Yield (case ID, mode, one-based user turn, events) after matching the sealed record.

    Exhaust the iterator to check completeness. Optional audit receives file count and exclusions.
    """
    data = archived("逐题结果.json")
    manifest = archived("第四轮原始结果指纹.json")
    meta = data["settings"]
    raw = checked(ROOT / "data/eval/case_testset_v1.1.jsonl", meta["data_sha"])
    cases = {r["id"]: r for r in map(json.loads, raw.splitlines())}
    require(len(cases) == len(meta["ids"]) == 100 and set(cases) == set(meta["ids"])
            and meta["verify_retries"] == 3 and meta["max_refs"] == 6, "题集或预算异常")
    modes = ("loop", "pipeline")
    expected = {}
    for arm in data["records"]:
        qid, mode = arm["row"]["id"], arm["mode"]
        case = cases[qid]
        prompts = case.get("turns") or [case["question"]]
        for i, (question, turn) in enumerate(zip(prompts, arm["turns"], strict=True), 1):
            key = mode, question.strip()
            require(key not in expected and mode in modes, "同模式有重复问题")
            expected[key] = qid, i, turn
    require(len(data["records"]) == 200 and len(expected) == 240, "题对缺失")
    hashes = {k: v for k, v in manifest.items() if k.endswith("/traces/traces.eval.jsonl")}
    files = sorted(FORMAL.glob("batch-*/traces/traces.eval.jsonl"))
    require(set(hashes) == {p.relative_to(ROOT).as_posix() for p in files}, "正式轨迹文件缺失或新增")
    seen, excluded = set(), []
    for path in files:
        batch = path.parents[1]
        interrupted = [p.stem for p in FORMAL.glob(f"disruptions/*/{batch.name}/*.started")]
        for events, complete in sessions(checked(path, hashes[path.relative_to(ROOT).as_posix()])):
            begin = events[0]
            require(begin["session"] not in seen, "重复会话")
            seen.add(begin["session"])
            mode, prompt = begin.get("mode", "loop"), begin["question"]
            if not complete:
                require(len(interrupted) == 1, "缺少中断记录")
                name = interrupted.pop()
                case = cases[name.split("-")[0]]
                require(name.endswith("-" + mode) and prompt == (case.get("turns") or [case["question"]])[0].strip(),
                        "中断标记不符")
                excluded.append(name)
                continue
            require((mode, prompt) in expected, "额外或重复会话")
            qid, index, turn = expected.pop((mode, prompt))
            require((batch / f"{qid}-{mode}.started").is_file(), "正式启动标记不符")
            validate_turn(events, turn)
            yield qid, mode, index, events
        require(not interrupted, "中断标记缺少对应会话")
    require(not expected, "正式会话缺失")
    if audit is not None:
        audit.update(files=len(files), excluded_interrupted=excluded, data_sha=meta["data_sha"])


def retry_report():
    audit = {}
    stats = {m: dict(turns=0, verifications=0, retries=[]) for m in ("loop", "pipeline")}
    for qid, mode, index, events in iter_verified_turns(audit=audit):
        stats[mode]["turns"] += 1
        stats[mode]["verifications"] += sum(e["event"] == "verify" for e in events)
        stats[mode]["retries"].extend(dict(id=qid, turn=index, **r) for r in retry_events(events))
    for section in stats.values():
        rows = section["retries"]
        targets = [r for r in rows if r["target"]]
        calls = [r for r in targets if r["continued"]]
        section["counts"] = dict(
            retries=len(rows), continued=sum(r["continued"] for r in rows), empty=sum(r["empty"] for r in rows),
            target_events=len(targets), target_cases=len({r["id"] for r in targets}),
            target_turns=len({(r["id"], r["turn"]) for r in targets}),
            historical_next_outcomes=dict(Counter(r["next_outcome"] for r in targets)),
            target_continued=len(calls), continued_cases=len({r["id"] for r in calls}),
            continued_turns=len({(r["id"], r["turn"]) for r in calls}),
            explicit_changes=sum(r["changed"] and r["explicit"] for r in calls),
            unrelated_continued=sum(r["continued"] and not r["target"] for r in rows),
            unrelated_changes=sum(r["changed"] and not r["target"] for r in rows),
        )
    return dict(**audit, **stats)


def compute():
    money = archived("金额专项复核.json")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CIVIL_QA_")}
    env.update(money["source"]["flags"], CIVIL_QA_OFFLINE="1", CIVIL_QA_PROVIDER="fake",
               CIVIL_QA_OBS="0", CIVIL_QA_GUARD="0")
    with patch.dict(os.environ, env, clear=True):
        return dict(
            inputs={**HASHES, "articles.jsonl": money["source"]["index_sha"]},
            scope="金额为已知构造案例。空稿仅比较同会话后续存在决策时 stage_retry 对相同占位反馈的改动，"
                  "不还原历史提示或判断服务是否收到。原始模型报文不全，无法推测错层频次或新通过率。",
            money=money_report(money), basis_retry=retry_report(),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = compute()
    payload = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if args.write:
        with OUTPUT.open("xb") as f:
            f.write(payload)
    if args.check:
        require(OUTPUT.read_bytes() == payload, "回放与报告不符")
        print("复算一致")
    for name, data in result["money"].items():
        print(name, data["matched"], "/ 35", data["changed"])
    for name in ("loop", "pipeline"):
        print(name, result["basis_retry"][name]["counts"])


if __name__ == "__main__":
    main()
