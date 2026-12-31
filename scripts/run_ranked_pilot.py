"""Fixed 10-pair pilot. Preflight and --freeze are local. Only --run requests generation."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import run_fair_pairs as base
from scripts.fair_profile import ENDPOINT
from scripts.run_fair_pairs import ROOT, digest, require
from scripts.run_grounded_pairs import FLAGS, PUB

WORK = ROOT / "tests/_tmp/ranked-pilot-20261231"
STOP = WORK / "pause"
IDS = "T58 T92 T01 T91 T65 T53 T43 T29 T18 T47".split()
MODES = ("baseline", "ranked")
REGISTRATION = ROOT / "docs/preregister/2026-12-31-候选排序十题试验.md"


def route(mode):
    if mode not in MODES:
        raise ValueError("unknown arm")
    return dict(FLAGS, CIVIL_QA_RANKED_BRIEF=str(MODES.index(mode)), CIVIL_QA_TURN_EVIDENCE="1",
                CIVIL_QA_MONEY_FORMAT="0", CIVIL_QA_MONEY_CONFLICT="0", CIVIL_QA_ANSWER_SHAPE="0",
                CIVIL_QA_BASIS_RETRY="0")


def plan(worker):
    if worker not in range(1, 5):
        raise ValueError("unknown worker")
    for i in range(worker, len(IDS) + 1, 4):
        for arm in MODES if i % 2 else reversed(MODES):
            yield i, IDS[i - 1], arm


def guard_requests():
    """Keep the existing transport and observability, stop across workers before a retry."""
    from app import net

    def before(request):
        if STOP.exists() or str(request.url) != ENDPOINT + "/chat/completions" or request.method != "POST":
            STOP.touch()
            raise RuntimeError("pilot paused or unexpected endpoint")

    def after(response):
        if response.status_code in {401, 403, 404, 429}:
            STOP.touch()

    original = net.new_client

    def guarded(*args, **kwargs):
        client = original(*args, **kwargs)
        client.event_hooks["request"].append(before)
        client.event_hooks["response"].append(after)
        return client

    net.new_client = guarded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("--worker", type=int, choices=range(1, 5), default=1)
    args = parser.parse_args()
    local = WORK / f"batch-{args.worker}"
    base.activate(local)
    os.environ.update(route("baseline"))
    from app import observe
    from app.config import load_config
    from app.eval import load_questions
    from app.judge import must_not_kind
    from app.loop.driver import OpenAIDriver, build_driver
    from app.loop.engine import Engine
    from app.retrieval.hybrid import Retriever
    from app.security.pii import mask

    cfg = load_config()
    base.check_config(cfg)
    require(type(build_driver(cfg)) is OpenAIDriver and cfg.verify.max_refs == cfg.verify.max_citations == 6
            and cfg.security.mask_pii and cfg.verify.number_anchor and cfg.loop.verify_max_retries == 3, "config drift")
    source = json.loads((PUB / "settings.json").read_bytes())
    meta = base.settings(cfg, IDS)
    for key in meta.keys() - {"ids", "flags", "app_sha"}:
        require(meta[key] == source[key], "baseline drift: " + key)
    require(dict(meta["flags"], **FLAGS) == source["flags"], "profile drift")
    meta.update(runner_sha=digest(Path(__file__)), registration_sha=digest(REGISTRATION), workers=4,
                arms={arm: route(arm) for arm in MODES}, max_refs=6)
    cases = load_questions(base.DATA)
    by_id = {r["id"]: r for r in cases}
    prompts = [q for i in IDS for q in (by_id[i].get("turns") or [by_id[i]["question"]])]
    require(len(prompts) == 12 and not any(mask(q)[1] for q in prompts), "unexpected pilot inputs")
    retriever = Retriever(cfg)
    require(len(retriever.articles) == 3154 and retriever.health["vector_active"]
            and retriever.health["rerank_active"] and retriever.reranker.depth == 24, "index not ready")
    lock = WORK / "settings.json"
    if args.freeze:
        require(not lock.exists(), "already frozen")
        base.write_once(lock, meta)
    if lock.exists() or args.run:
        require(json.loads(lock.read_bytes()) == meta, "frozen settings drift")
    print("ready", base.MODEL, meta["app_sha"][:12], args.worker, flush=True)
    if not args.run:
        return

    require(not STOP.exists(), "pilot paused")
    base.WORK = WORK
    for name in ("pairs", "claims"):
        (WORK / name).mkdir(exist_ok=True)
    (local / "launched").touch(exist_ok=False)
    guard_requests()
    observe.configure(local / "OBS.db", record_payload=False)
    conn = sqlite3.connect(local / "OBS.db")
    conn.row_factory = sqlite3.Row
    failed = 0
    try:
        for position, qid, arm in plan(args.worker):
            require(not STOP.exists(), "pilot paused")
            os.environ.update(route(arm))
            codes = base.run_arm(by_id[qid], arm, position, Engine, cfg, retriever, conn, local, must_not_kind(cases))
            require(codes is not None, "duplicate arm")
            failed = failed + 1 if codes and 200 not in codes else 0
            require(failed < 2 and not STOP.exists(), "provider interruption")
    except BaseException:
        STOP.touch()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
