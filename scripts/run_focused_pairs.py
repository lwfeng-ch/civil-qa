"""The registered 20-pair follow-up. No generation unless --run is explicitly supplied."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import random
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import run_fair_pairs as base
from scripts.run_fair_pairs import digest, require

WORK = ROOT / "tests/_tmp/focused-20261228/formal"
PUB = ROOT / "论文/写作准备/复核证据/第三轮20对"
SAMPLE = PUB / "固定样本.json"
FLAGS = {
    "CIVIL_QA_FOCUSED": "1",
    "CIVIL_QA_OBS": "0",
    "CIVIL_QA_GUARD": "0",
    "CIVIL_QA_REF_BUDGET": "0",
    "CIVIL_QA_FINAL_BACKFILL": "0",
    "CIVIL_QA_DOMAIN_ROUTE": "0",
}


def select(cases):
    frozen = json.loads(SAMPLE.read_text("utf8"))
    groups = dict(single=10, cross=2, multi=4, refuse=2, adversarial=2)
    rng = random.Random(42)
    ids = [
        qid
        for label, n in groups.items()
        for qid in rng.sample([row["id"] for row in cases if row["category"] == label], n)
    ]
    rng.shuffle(ids)
    require(frozen == dict(seed=42, groups=groups, ids=ids, dataset=digest(base.DATA)), "sample drift")
    require(len(set(ids)) == 20 and len(cases) == len({r["id"] for r in cases}) == 100, "sample size")
    return ids


def check_resources():
    expected = json.loads((PUB / "前两轮指纹.json").read_text("utf8"))
    current = [
        base.DATA,
        ROOT / "app/judge.py",
        ROOT / "config.yaml",
        Path(base.__file__),
        ROOT / "scripts/fair_profile.py",
        ROOT / "scripts/run_eval.py",
    ]
    current += [p for p in base.ASSETS.rglob("*") if p.is_file()]
    for file in current:
        require(digest(file) == expected[file.relative_to(ROOT).as_posix()], "changed asset: " + file.name)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--step", type=int, choices=(1, 2, 3), default=1)
    args = parser.parse_args()
    require(1 <= args.start <= args.step, "invalid worker")
    local = WORK / f"batch-{args.start:03}-{args.step}"
    base.activate(local)
    os.environ.update(FLAGS)

    from app import observe
    from app.config import load_config
    from app.eval import load_questions
    from app.judge import must_not_kind
    from app.loop import focused
    from app.loop.driver import OpenAIDriver, build_driver
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline
    from app.retrieval.hybrid import Retriever

    cfg = load_config()
    base.check_config(cfg)
    require(type(build_driver(cfg)) is OpenAIDriver and focused.enabled(), "wrong model or flags")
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
        max_links=2,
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
        base.write_once(lock, meta)
    print("ready", base.MODEL, meta["app_sha"][:12], args.start, args.step, flush=True)
    if not args.run:
        return
    require(meta == json.loads(lock.read_text("utf8")), "settings drift")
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
