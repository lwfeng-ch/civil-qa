"""Check the completed 24 passed turns against local traces and OBS without issuing any requests."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
import sys
from pathlib import Path
from zipfile import ZipFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.replay_ranked_brief import INDEX, compare_block
from scripts.run_ranked_pilot import REGISTRATION, plan
from scripts.summarize_ranked_pilot import ARMS, DATA, ROOT, WORK, RecordError, require, summarize

OUT = ROOT / "reports/2026-12-31-十题轨迹核对.json"
STAGES = ("retrieved", "kept", "listed", "cited")
ARCHIVE = ROOT / "reports/2026-12-31-十题回放依赖"
REPLAY_SHA = "f2cbc21b77f2d099bbd29fa7870b03eced064eef65decbb9ea7069d8336768c6"


def verify_replay(root: Path, archive: Path, lock_sha: str, app_sha: str) -> None:
    """Verify every original source byte, then the live selector and its imports."""
    def checked(path: Path, digest: str) -> bytes:
        require(path.is_file(), f"复算依赖缺失 {path.name}")
        data = path.read_bytes()
        require(sha256(data).hexdigest() == digest, f"复算依赖指纹变化 {path.name}")
        return data

    lock = json.loads(checked(archive / "replay.json", lock_sha))
    manifest = json.loads(checked(archive / "sha256.json", lock["manifest_sha"]))
    sources = manifest["sources"]
    app = sha256()
    # The archive preserves the original Windows Path ordering. Never import or extract it.
    with ZipFile(BytesIO(checked(archive / "app-sources.zip", lock["archive_sha"]))) as bundle:
        require(bundle.namelist() == list(sources), "归档源码清单或顺序不符")
        for name, digest in sources.items():
            data = bundle.read(name)
            require(sha256(data).hexdigest() == digest, "归档源码指纹变化")
            app.update(name.encode())
            app.update(data)
    require(app.hexdigest() == manifest["app_sha"] == app_sha, "历史应用总指纹变化")
    for name in lock["dependencies"]:
        checked(root / name, sources[name])
    for name, digest in lock["scripts"].items():
        checked(root / name, digest)


def split_turns(events):
    batch: list[dict] = []
    for event in events:
        require((event["event"] == "start") == (not batch) and event["seq"] == len(batch) + 1,
                "起点或事件序号不符")
        require(not batch or event["session"] == batch[0]["session"], "轨迹会话交错")
        batch.append(event)
        if event["event"] == "final":
            yield batch
            batch = []
    require(not batch, "末尾轨迹不完整")


def classify(gold, retrieved, kept, listed, cited):
    missing = gold - cited
    require(listed <= kept <= retrieved, "检索、回填和清单包含关系异常")
    return dict(not_retrieved=sorted(missing - retrieved), not_kept=sorted(missing & (retrieved - kept)),
                not_listed=sorted(missing & (kept - listed)), listed_unused=sorted(missing & listed))


def check_alignment(events, citations):
    """Do not allow a later search or another user turn to justify this block."""
    this_block: set[str] = set()
    this_turn: set[str] = set()
    for e in events:
        if e["event"] == "search":
            this_block.update(e["hits"])
            this_turn.update(e["hits"])
        elif e["event"] == "observation":
            require(set(e["kept"]) <= this_block, "回填缺少当块检索记录")
            this_block.clear()
    require(set(citations) <= this_turn, "引用缺少当问检索记录")


def assess(record, turns, corpus):
    row, mode = record["row"], record["mode"]
    gold, cited = set(row["gold"]), set(row["citations"])
    retrieved: set[str] = set()
    kept: set[str] = set()
    listed: set[str] = set()
    retries: Counter[str] = Counter()
    blocks = slots = 0
    for detail, turn in zip(row["turn_details"], record["turns"], strict=True):
        events = next(turns, None)
        if not events or events[0]["question"] != detail["question"]:
            raise RecordError("问题顺序或问数不符")
        check_alignment(events, detail["citations"])
        final = events[-1]
        status = "pass" if detail["status"] == "passed" else detail["status"]
        require(final["status"] == status and final["citations"] == detail["citations"], "终态或引用不符")
        searches = [e for e in events if e["event"] == "search"]
        require(len(searches) == turn["searches"], "检索次数不符")
        retrieved.update(k for e in searches for k in e["hits"])
        for e in events:
            if e["event"] == "observation":
                ids = e["kept"]
                selected = compare_block(detail["question"], ids, corpus)[ARMS.index(mode)]
                kept.update(ids)
                listed.update(selected)
                blocks += 1
                slots += len(selected)
        checks = [e for e in events if e["event"] == "verify"]
        for e, saved in zip(checks, turn["verifications"], strict=True):
            require(all(e[k] == saved[k] for k in ("step", "status", "attempt", "checks", "citations")), "核验不符")
            if e["status"] == "retry":
                retries[e["step"]] += 1
    stages = dict(retrieved=retrieved, kept=kept, listed=listed, cited=cited)
    return dict(id=row["id"], gold=len(gold), blocks=blocks, slots=slots, retries=dict(retries),
                http_unknown=sum(c["status_code"] is None for c in record["calls"]),
                hits={k: sorted(gold & group) for k, group in stages.items()},
                missing=classify(gold, **stages), hits_outside_list=sorted(gold & (cited - listed)),
                citations_outside_list=len(cited - listed))


def totals(rows):
    def merge(field):
        counts: Counter[str] = Counter()
        for row in rows:
            for key, value in row[field].items():
                counts[key] += len(value) if isinstance(value, list) else value
        return dict(counts)

    return dict(gold=sum(r["gold"] for r in rows), references=merge("hits"), missing=merge("missing"),
                complete={s: sum(len(r["hits"][s]) == r["gold"] for r in rows) for s in STAGES},
                retries=merge("retries"), http_unknown=sum(r["http_unknown"] for r in rows),
                hits_outside_list=sum(len(r["hits_outside_list"]) for r in rows),
                citations_outside_list=sum(r["citations_outside_list"] for r in rows))


def audit():
    summary = summarize(WORK, DATA)
    require(not summary["errors"] and summary["paired"] == 10, "需先核对完整配对")
    meta = json.loads((WORK / "settings.json").read_bytes())
    verify_replay(ROOT, ARCHIVE, REPLAY_SHA, meta["app_sha"])
    require(sha256(REGISTRATION.read_bytes()).hexdigest() ==
            meta["registration_sha"] and sha256((ROOT / "scripts/run_ranked_pilot.py").read_bytes()).hexdigest()
            == meta["runner_sha"], "代码或登记变化")
    data = (ROOT / INDEX).read_bytes()
    require(sha256(data).hexdigest() == meta["assets"][INDEX], "法条库变化")
    corpus = {a["id"]: a["text"] for a in map(json.loads, data.splitlines())}
    rows: dict[str, list[dict]] = {m: [] for m in ARMS}
    inputs = {}
    for n in range(1, 5):
        folder = WORK / f"batch-{n}"
        trace = (folder / "traces/traces.eval.jsonl").read_bytes()
        turns = split_turns(map(json.loads, trace.splitlines()))
        attempts = []
        for pos, qid, mode in plan(n):
            raw = (WORK / f"pairs/{qid}-{mode}.json").read_bytes()
            pair = summary["pairs"][pos - 1]
            require(pair["id"] == qid and sha256(raw).hexdigest() == pair[mode]["sha256"], "记录变化")
            record = json.loads(raw)
            attempts.extend(record["calls"])
            rows[mode].append(dict(assess(record, turns, corpus), pair_sha=pair[mode]["sha256"]))
        require(next(turns, None) is None, "存在额外轨迹")
        with closing(sqlite3.connect((folder / "OBS.db").as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            observed = [dict(r) for r in db.execute(
                "SELECT model,status_code,input_tokens,output_tokens,latency_ms FROM obs_spans "
                "WHERE type='generation' ORDER BY rowid")]
        require(attempts == observed, "调用与观测不符")
        inputs[folder.name] = dict(trace_sha=sha256(trace).hexdigest(), attempts=len(attempts))
    return dict(settings_sha=summary["settings_sha"], inputs=inputs,
                summary={m: totals(v) for m, v in rows.items()}, rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true")
    action.add_argument("--write", action="store_true")
    args = parser.parse_args()
    result = audit()
    raw = (json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    if args.write:
        with OUT.open("xb") as fp:
            fp.write(raw)
    if args.check:
        require(OUT.read_bytes() == raw, "与冻结报告不符")
        print("复算一致")
    print(json.dumps(result["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
