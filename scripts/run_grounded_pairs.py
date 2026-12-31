"""The registered 100-pair fourth round. No generation unless --run is explicitly supplied."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import run_fair_pairs as base
from scripts.run_fair_pairs import digest, require

WORK = ROOT / "tests/_tmp/grounded-20261228/formal"
PUB = ROOT / "论文/写作准备/复核证据/第四轮100对"
SAMPLE = PUB.parent / "优化后双模式/settings.json"
FLAGS = {
    "CIVIL_QA_GROUNDED": "1",
    "CIVIL_QA_EVENT_YEARS": "1",
    "CIVIL_QA_NUMBER_QUESTION_EXEMPT": "0",
    "CIVIL_QA_ANSWER_QUALITY": "off",
    "CIVIL_QA_FOCUSED": "1",
    "CIVIL_QA_OBS": "0",
    "CIVIL_QA_GUARD": "0",
    "CIVIL_QA_REF_BUDGET": "0",
    "CIVIL_QA_FINAL_BACKFILL": "0",
    "CIVIL_QA_DOMAIN_ROUTE": "0",
}


def select(cases):
    frozen = json.loads(SAMPLE.read_text("utf8"))
    ids = frozen["ids"]
    require(frozen["data_sha"] == digest(base.DATA), "data drift")
    require(len(ids) == len(cases) == len(set(ids)) == 100 and {r["id"] for r in cases} == set(ids), "sample")
    return ids


def check_resources():
    expected = json.loads((PUB / "前三轮指纹.json").read_text("utf8"))
    for filename, value in expected.items():
        require(digest(ROOT / filename) == value, "changed asset: " + filename)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--step", type=int, choices=range(1, 7), default=1)
    args = parser.parse_args()
    require(1 <= args.start <= args.step, "invalid worker")
    local = WORK / f"batch-{args.start:03}-{args.step}"
    base.activate(local)
    os.environ.update(FLAGS)

    from app import observe
    from app.config import load_config
    from app.eval import load_questions
    from app.judge import must_not_kind
    from app.loop import grounded
    from app.loop.driver import OpenAIDriver, build_driver
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline
    from app.retrieval.hybrid import Retriever

    cfg = load_config()
    base.check_config(cfg)
    require(type(build_driver(cfg)) is OpenAIDriver and grounded.enabled(), "wrong model or flags")
    require(
        cfg.verify.number_anchor
        and cfg.verify.max_refs == cfg.verify.max_citations == 6
        and cfg.loop.verify_max_retries == 3
        and cfg.security.mask_pii,
        "safety or budget changed",
    )
    check_resources()
    cases = load_questions(base.DATA)
    ids = select(cases)
    by_id = {row["id"]: row for row in cases}
    meta = base.settings(cfg, ids)
    meta["flags"].update(FLAGS)
    meta.update(
        max_refs=cfg.verify.max_refs,
        number_anchor=cfg.verify.number_anchor,
        sample_sha=digest(SAMPLE),
        runner_sha=digest(Path(__file__)),
        max_links=3,
    )
    old = json.loads((PUB.parent / "优化后双模式/settings.json").read_text("utf8"))
    for key in (
        "model",
        "temperature",
        "max_tokens",
        "top_p",
        "wall_time_s",
        "max_turns",
        "timeout_s",
        "verify_retries",
        "config_sha",
        "judge_sha",
        "data_sha",
        "top_k",
        "assets",
    ):
        require(meta[key] == old[key], "drift: " + key)
    retriever = Retriever(cfg)
    require(
        len(retriever.articles) == 3154
        and retriever.health["vector_active"]
        and retriever.health["rerank_active"]
        and retriever.reranker.depth == 24,
        "index not ready",
    )
    lock = WORK / "settings.json"
    if args.freeze:
        require(not (PUB / "settings.json").exists(), "published config already present")
        base.write_once(lock, meta)
        base.write_once(PUB / "settings.json", meta)
    print("ready", base.MODEL, meta["app_sha"][:12], args.start, args.step, flush=True)
    if not args.run:
        return
    require(
        meta == json.loads(lock.read_text("utf8")) == json.loads((PUB / "settings.json").read_text("utf8")),
        "settings drift",
    )
    # Run in a dedicated process and explicitly rebind the existing capture helper's output directory.
    base.WORK = WORK
    for name in ("pairs", "claims"):
        (WORK / name).mkdir(exist_ok=True)
    db = local / "OBS.db"
    observe.configure(db, record_payload=False)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    kind = must_not_kind(cases)
    bad = 0
    try:
        for n in range(args.start, len(ids) + 1, args.step):
            arms = [("loop", Engine), ("pipeline", FixedPipeline)]
            if n % 2 == 0:
                arms.reverse()
            for arm, cls in arms:
                if (WORK / "pause").exists():
                    return
                codes = base.run_arm(by_id[ids[n - 1]], arm, n, cls, cfg, retriever, conn, local, kind)
                if codes is None:
                    continue
                bad = bad + 1 if codes and 200 not in codes else 0
                if bad >= 2 or (codes and codes[-1] == 429):
                    (WORK / "pause").touch()
                    print("provider interrupted", flush=True)
                    return
    except Exception:
        (WORK / "pause").touch()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
