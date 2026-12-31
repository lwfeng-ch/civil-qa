"""Reproducible paired production run. Preflight only unless --run is explicit."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.fair_profile import ASSETS, MODEL, activate, check_config, profile

WORK = ROOT / "tests/_tmp/fair-20261228/formal"
DATA = ROOT / "data/eval/case_testset_v1.1.jsonl"


def require(ok, cause):
    if not ok:
        raise RuntimeError(cause)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_once(path, contents):
    pending = path.with_suffix(".tmp")
    with pending.open("x", encoding="utf8") as fp:
        json.dump(contents, fp, ensure_ascii=False, indent=2)
    require(not path.exists(), "refusing to replace an existing result")
    pending.rename(path)


def settings(cfg, ids):
    from app.loop.protocol import build_system_prompt
    prompts = [build_system_prompt(pipeline=m) for m in (False, True)]
    require("submit_plan" in prompts[0] and "submit_plan" not in prompts[1], "action prompts")
    hashes = [hashlib.sha256(t.encode()).hexdigest() for t in prompts]
    app = hashlib.sha256()
    for path in sorted((ROOT / "app").rglob("*.py")):
        app.update(path.relative_to(ROOT).as_posix().encode())
        app.update(path.read_bytes())
    files = [Path(__file__), ROOT / "scripts/fair_profile.py", ROOT / "scripts/run_eval.py"]
    files += [f for f in sorted(ASSETS.rglob("*")) if f.is_file() and f.suffix in
              (".npy", ".onnx", ".json", ".pkl", ".jsonl")]
    return dict(ids=ids, model=MODEL, data_sha=digest(DATA), config_sha=digest(ROOT / "config.yaml"),
                judge_sha=digest(ROOT / "app/judge.py"), app_sha=app.hexdigest(),
                prompt_sha=hashes[0], pipeline_prompt_sha=hashes[1], flags=profile(),
                assets={f.relative_to(ROOT).as_posix(): digest(f) for f in files},
                top_k=cfg.retrieval.top_k, temperature=cfg.llm.temperature, top_p=cfg.llm.top_p,
                max_tokens=cfg.llm.max_tokens, max_turns=cfg.loop.max_turns,
                timeout_s=cfg.llm.timeout_s, wall_time_s=cfg.loop.wall_time_s,
                verify_retries=cfg.loop.verify_max_retries, retriever="BM25+ONNX", vector=True, rerank=True)


def validate(record, num, mode, qid):
    row, turns, calls = record["row"], record["turns"], record["calls"]
    require((record["position"], record["mode"], row["id"]) == (num, mode, qid), "unexpected saved row")
    require(row["status"] != "error" and (calls or row["status"] == "blocked"), "incomplete arm")
    require(all(c["model"] == MODEL for c in calls), "model changed")
    require(turns and record["retrieval_health"] in ("healthy", "no_search", "degraded")
            and not any(t["checks"] for t in turns), "missing health or trace")
    for turn in turns:
        require(len(turn["layers"]) == turn["searches"], "missing searches")
        for layer in turn["layers"]:
            require(layer["vector_status"] == "healthy" and layer["rerank_status"] in
                    ("healthy", "too_few_candidates", "low_spread"), "hybrid retrieval failure")
    codes = [c["status_code"] for c in calls]
    require(not any(code in (401, 403, 404) for code in codes), "provider rejected")
    return codes


def run_arm(item, mode, num, cls, cfg, retriever, conn, local, kind):
    from app.eval import evaluate_item
    from app.eval_health import combine_health
    from app.eval_worker import Capture
    from app.loop.driver import build_driver

    name = f"{item['id']}-{mode}"
    path = WORK / "pairs" / (name + ".json")
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf8"))
        validate(previous, num, mode, item["id"])
        return None
    # A crash may leave an unmatched claim. Reconcile with traces and OBS before manually archiving it.
    (WORK / "claims" / name).touch(exist_ok=False)
    (local / (name + ".started")).touch(exist_ok=False)
    seq = conn.execute("select coalesce(max(rowid),0) from obs_spans").fetchone()[0]
    capture = Capture(lambda: cls(cfg, retriever=retriever, driver=build_driver(cfg)))
    start = datetime.now().isoformat(timespec="milliseconds")
    t0 = time.monotonic()
    row, _ = evaluate_item(item, capture, kind, local / "traces", False)
    elapsed = round(time.monotonic()-t0, 3)
    calls = [dict(r) for r in conn.execute(
        "select model,status_code,input_tokens,output_tokens,latency_ms from obs_spans "
        "where rowid>? and type='generation' order by rowid", (seq,))]
    measured = sum(c["input_tokens"] + c["output_tokens"] for c in calls)
    turns = []
    for turn in capture.turns:
        events = turn["events"]
        searches = [{k: e["fields"].get(k) for k in ("retrieval_status", "vector_status", "rerank_status")}
                    for e in events if e["event"] == "search"]
        turns.append(dict(status=turn["status"], health=turn["retrieval_status"], searches=len(searches),
                          layers=searches, actions=[e["fields"].get("tool") for e in events if e["event"] == "decision"],
                          checks=turn["missing"], cited=turn["citations"],
                          verifications=[e["fields"] for e in events if e["event"] == "verify"]))
    health = combine_health([t["health"] for t in turns])
    record = dict(position=num, mode=mode, start=start, elapsed=elapsed, row=row, turns=turns,
                  retrieval_health=health, calls=calls, measured=measured)
    try:
        codes = validate(record, num, mode, item["id"])
    except Exception:
        (WORK / "pause").touch()
        write_once(local / (name + ".invalid.json"), record)
        raise
    write_once(path, record)
    print(num, item["id"], mode, row["status"], elapsed, measured, health, codes, flush=True)
    return codes


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--end", type=int, default=100)
    parser.add_argument("--step", type=int, choices=range(1, 5), default=1)
    args = parser.parse_args()
    require(1 <= args.start <= args.end <= 100 and not (args.run and args.freeze), "batch options")
    local = WORK / f"batch-{args.start:03}-{args.step}"
    activate(local)
    os.environ.update(CIVIL_QA_OBS="0", CIVIL_QA_GUARD="0")
    from app import observe
    from app.config import load_config
    from app.eval import load_questions
    from app.judge import must_not_kind
    from app.loop.driver import OpenAIDriver, build_driver
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline
    from app.retrieval.hybrid import Retriever
    from scripts.run_eval import stratify_indices

    cfg = load_config()
    check_config(cfg)
    require(type(build_driver(cfg)) is OpenAIDriver, "unexpected driver")
    cases = load_questions(DATA)
    first = stratify_indices(cases, 24, seed=42)
    order = first + [i for i in range(len(cases)) if i not in first]
    ids = [cases[i]["id"] for i in order]
    require(len(ids) == len(set(ids)) == 100, "question IDs")
    require(digest(ASSETS / "index/bm25.pkl") == "e94ca4a1cc4f4ee9ceaf6fe0eb7a9b9218c98dc9e1a926a7894236519abaaedb"
            and digest(ASSETS / "index/articles.jsonl") == "8ecbc854ed92cb8b0ba235d4b47dc1841fe014077cae5ec58dd16ce88894bc7b",
            "index differs from baseline")
    retriever = Retriever(cfg)
    require(len(retriever.articles) == 3154 and retriever.vector is not None
            and retriever.reranker is not None and retriever.reranker.depth == 24
            and retriever.health["vector_active"] and retriever.health["rerank_active"], "retrieval resources")
    meta = settings(cfg, ids)
    lock = WORK / "settings.json"
    if args.freeze:
        write_once(lock, meta)
    print("ready", MODEL, meta["app_sha"][:12], args.start, args.end, args.step, flush=True)
    if not args.run:
        return
    require(json.loads(lock.read_text(encoding="utf8")) == meta, "changed configuration")
    for sub in ("pairs", "claims"):
        (WORK / sub).mkdir(exist_ok=True)
    db = local / "OBS.db"
    observe.configure(db, record_payload=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    bad = 0
    kind = must_not_kind(cases)
    try:
        for num in range(args.start, args.end+1, args.step):
            if (WORK / "pause").exists():
                return
            arms = [("loop", Engine), ("pipeline", FixedPipeline)]
            if num % 2 == 0:
                arms.reverse()
            for mode, cls in arms:
                codes = run_arm(cases[order[num-1]], mode, num, cls, cfg, retriever, conn, local, kind)
                if codes is None:
                    continue
                bad = bad + 1 if codes and 200 not in codes else 0
                if bad >= 2 or (codes and codes[-1] == 429):
                    (WORK / "pause").touch()
                    print("provider interrupted", flush=True)
                    return
    finally:
        conn.close()


if __name__ == "__main__":
    main()
