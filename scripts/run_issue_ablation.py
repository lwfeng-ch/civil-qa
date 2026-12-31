"""Registered ten-question 2x2 ablation. Only --run allows model requests."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from functools import partial
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import run_fair_pairs as base, run_ranked_pilot as pilot
from scripts.fair_profile import ENDPOINT
from scripts.run_fair_pairs import ROOT, digest, require

WORK = ROOT / "tests/_tmp/issue-ablation-20261231"
REGISTRATION = ROOT / "docs/preregister/2026-12-31-争点双因素消融.md"
PILOT_SHA = "575395ac720b7209c6fa30a4b5674099cbe72019f7a141aa99b413e5c79ce210"
IDS = pilot.IDS.copy()
MODES = ("baseline", "guide", "check", "both")
ORDERS = (
    ("baseline", "guide", "both", "check"),
    ("guide", "check", "baseline", "both"),
    ("check", "both", "guide", "baseline"),
    ("both", "baseline", "check", "guide"),
)


def route(mode):
    if mode not in MODES:
        raise ValueError("unknown arm")
    return dict(pilot.route("baseline"), CIVIL_QA_ISSUE_GUIDE=str(int(mode in ("guide", "both"))),
                CIVIL_QA_ISSUE_CHECK=str(int(mode in ("check", "both"))))


def plan(worker):
    if worker not in range(1, 5):
        raise ValueError("unknown worker")
    for i in range(worker, len(IDS) + 1, 4):
        for arm in ORDERS[worker - 1]:
            yield i, IDS[i - 1], arm


@contextmanager
def pause_on_failure(active):
    # Cover the entire live invocation, including config, hashes, imports and OBS setup.
    try:
        yield
    except BaseException:
        if active:
            WORK.mkdir(parents=True, exist_ok=True)
            (WORK / "pause").touch()
        raise


def require_start(worker):
    require(not (WORK / "pause").exists(), "ablation paused")
    require(worker == 1 or (WORK / "batch-1/http-200").is_file(), "first worker has no HTTP 200")


def before_request(request):
    if ((WORK / "pause").exists() or str(request.url) != ENDPOINT + "/chat/completions"
            or request.method != "POST"):
        (WORK / "pause").touch()
        raise RuntimeError("ablation paused or unexpected endpoint")


def after_response(worker, response):
    if response.status_code in {401, 403, 404, 429}:
        (WORK / "pause").touch()
    elif worker == 1 and response.status_code == 200:
        (WORK / "batch-1/http-200").touch()


@contextmanager
def guard_requests(worker):
    from app import net

    original = net.new_client

    def guarded(*args, **kwargs):
        client = original(*args, **kwargs)
        client.event_hooks["request"].append(before_request)
        client.event_hooks["response"].append(partial(after_response, worker))
        return client

    with patch.object(net, "new_client", guarded):
        yield


def check_calls(failed, codes):
    require(codes is not None, "duplicate arm")
    failed = failed + 1 if codes and 200 not in codes else 0
    require(failed < 2 and not (WORK / "pause").exists(), "provider interruption")
    return failed


def settings(cfg):
    prior = pilot.WORK / "settings.json"
    require(digest(prior) == PILOT_SHA, "previous pilot settings changed")
    source = json.loads(prior.read_bytes())
    meta = base.settings(cfg, IDS)
    for key in meta.keys() - {"app_sha"}:
        require(meta[key] == source[key], "baseline drift: " + key)
    require(pilot.route("baseline") == source["arms"]["baseline"]
            and digest(Path(pilot.__file__)) == source["runner_sha"], "pilot profile drift")
    meta.update(runner_sha=digest(Path(__file__)), registration_sha=digest(REGISTRATION),
                pilot_sha=PILOT_SHA, workers=4, orders=[list(row) for row in ORDERS],
                arms={arm: route(arm) for arm in MODES}, max_refs=6,
                grounded_runner_sha=digest(ROOT / "scripts/run_grounded_pairs.py"))
    return meta


def check_lock(meta, *, live):
    lock = WORK / "settings.json"
    if live or lock.exists():
        require(json.loads(lock.read_bytes()) == meta, "frozen settings drift")


def execute(args):
    worker = args.worker
    local = WORK / f"batch-{worker}"
    if args.run:
        require_start(worker)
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
            and cfg.security.mask_pii and cfg.verify.number_anchor and cfg.loop.verify_max_retries == 3,
            "config drift")
    meta = settings(cfg)
    cases = load_questions(base.DATA)
    by_id = {r["id"]: r for r in cases}
    prompts = [q for i in IDS for q in (by_id[i].get("turns") or [by_id[i]["question"]])]
    require(len(prompts) == 12 and not any(mask(q)[1] for q in prompts), "unexpected ablation inputs")
    retriever = Retriever(cfg)
    require(len(retriever.articles) == 3154 and retriever.health["vector_active"]
            and retriever.health["rerank_active"] and retriever.reranker.depth == 24, "index not ready")
    if args.freeze:
        lock = WORK / "settings.json"
        require(not lock.exists() and not (WORK / "pause").exists(), "already frozen or paused")
        base.write_once(lock, meta)
    check_lock(meta, live=args.run)
    print("ready", base.MODEL, meta["app_sha"][:12], worker, flush=True)
    if not args.run:
        return

    require_start(worker)
    for name in ("pairs", "claims"):
        (WORK / name).mkdir(exist_ok=True)
    (local / "launched").touch(exist_ok=False)
    observe.configure(local / "OBS.db", record_payload=False)
    with (closing(sqlite3.connect(local / "OBS.db")) as conn, guard_requests(worker),
          patch.object(base, "WORK", WORK)):
        conn.row_factory = sqlite3.Row
        failed = 0
        for position, qid, arm in plan(worker):
            require_start(worker)
            os.environ.update(route(arm))
            codes = base.run_arm(by_id[qid], arm, position, Engine, cfg, retriever, conn, local, must_not_kind(cases))
            failed = check_calls(failed, codes)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("--worker", type=int, choices=range(1, 5), default=1)
    with pause_on_failure("--run" in sys.argv[1:]):
        args = parser.parse_args()
        with patch.dict(os.environ):
            execute(args)


if __name__ == "__main__":
    main()
