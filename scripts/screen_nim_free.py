"""One-shot NVIDIA hosted prototype screen. Only --probe or --run sends requests."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import time
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import net
from app.config import load_config
from app.loop.driver import OpenAIDriver, Runtime, build_driver
from app.loop.evidence import EvidencePool
from app.observe.context import private_evaluation
from scripts import fair_profile
from scripts.run_fair_pairs import DATA, ROOT, digest, require, write_once
from scripts.run_ranked_pilot import route

WORK = ROOT / "tests/_tmp/nim-screen-20270101"
REG = ROOT / "docs/preregister/2027-01-01-NVIDIA免费端点筛选.md"
CATALOG = "07c3438ed9b73fe8e6fd96cb96fca22b5c4181d13839aa4c4299bc46f6371d7e"
MODELS = (fair_profile.MODEL, "nvidia/nemotron-3.5-bolt-e4b", "z-ai/glm-5.3-flash", "moonshotai/kimi-k3.1-pro",
          "minimaxai/minimax-m3.1-flash", "nvidia/nemotron-3.5-lightning-30b-a3b",
          "nvidia/nemotron-3-ultra-550b-a55b", "stepfun-ai/step-5-preview")
IDS = ("T92", "T91", "T18", "T43")
PROBE = "出租人提前收回房屋，承租人应核对哪些合同约定？"
ACTIVE = ContextVar("current_model_trial")


def configure():
    require(digest(WORK / "catalog.json") == CATALOG, "catalog drift")
    require(set(MODELS) <= set(json.loads((WORK / "catalog.json").read_bytes())), "model not in catalog")
    require(digest(DATA) == "6b321612a47759667ab0fc35a9a87b57b68c9aaa2081cb59348b6735202bd4fe", "unexpected dataset")
    fair_profile.activate(WORK / "local")
    os.environ.update(route("baseline"))
    os.environ.update(CIVIL_QA_ISSUE_GUIDE="1", CIVIL_QA_ISSUE_CHECK="1", CIVIL_QA_ISSUE_PARAGRAPH="1",
                      CIVIL_QA_ISSUE_MIXED="1", CIVIL_QA_OBS="0", CIVIL_QA_GUARD="0")
    cfg = load_config()
    fair_profile.check_config(cfg)
    return cfg


class StopTrial(Exception):
    """A blocked session must not be counted as another request."""


class Trial:
    def __init__(self, cfg, model, probe):
        require(model in MODELS, "unexpected model")
        self.model = model
        self.cap = 1 if probe else 6
        self.calls: list[dict] = []
        driver = build_driver(replace(cfg, llm=replace(cfg.llm, model=model)))
        require(type(driver) is OpenAIDriver and driver.base_url == fair_profile.ENDPOINT, "unexpected driver")
        driver.max_retries = 1
        driver.timeout_s = 45 if probe else 60
        driver.max_tokens = driver.max_tokens_cap = 1024 if probe else 4096
        self.driver = driver

    def decide(self, messages, runtime):
        if len(self.calls) >= self.cap or (WORK / "pause").exists():
            raise StopTrial("limit")
        if self.calls and self.calls[-1]["http"] != 200:
            raise StopTrial("service")
        token = ACTIVE.set(self)
        start = time.monotonic()
        try:
            decision = self.driver.decide(messages, runtime)
        finally:
            ACTIVE.reset(token)
        if not self.calls:
            raise StopTrial("blocked")
        self.calls[-1].update(seconds=round(time.monotonic()-start, 3), valid=decision.valid,
                              tool=decision.tool if decision.valid else "")
        if decision.transport_error:
            raise StopTrial("transport")
        return decision


def before_request(request):
    trial = ACTIVE.get()
    if ((WORK / "pause").exists() or request.method != "POST" or
            str(request.url) != fair_profile.ENDPOINT + "/chat/completions" or
            len(trial.calls) >= trial.cap or json.loads(request.content)["model"] != trial.model):
        (WORK / "pause").touch()
        raise StopTrial("blocked")
    trial.calls.append(dict(http=None, input=0, output=0))


def after_response(response):
    row = ACTIVE.get().calls[-1]
    row["http"] = response.status_code
    if response.status_code in (401, 402, 403, 429):
        (WORK / "pause").touch()
    if response.status_code == 200:
        response.read()
        try:
            usage = response.json().get("usage") or {}
            row["input"] = int(usage.get("prompt_tokens") or 0)
            row["output"] = int(usage.get("completion_tokens") or 0)
        except (AttributeError, ValueError, TypeError):
            row["usage_error"] = True


@contextmanager
def guard():
    original = net.new_client

    def client(*args, **kwargs):
        http = original(*args, **kwargs)
        http.follow_redirects = False
        http.event_hooks["request"].append(before_request)
        http.event_hooks["response"].append(after_response)
        return http

    with patch.object(net, "new_client", client):
        yield


def probe_one(cfg, model):
    trial = Trial(cfg, model, True)
    messages = [
        dict(role="system", content='只输出一个 JSON 对象。将用户问题分解为两条简短的中文法条检索词，严格按'
             '{"tool":"submit_plan","args":{"queries":["检索词一","检索词二"]}} 提交。'),
        dict(role="user", content=PROBE),
    ]
    start = time.monotonic()
    passed = False
    status = "invalid"
    try:
        with private_evaluation():
            d = trial.decide(messages, Runtime(PROBE, EvidencePool(), 1, time.time()+45))
        passed = bool(d.valid and d.tool == "submit_plan" and any(re.search("[一-鿿]", q) for q in d.queries)
                      and trial.calls[-1]["http"] == 200)
        status = "ok" if passed else "invalid"
    except StopTrial as exc:
        status = str(exc)
    except Exception as exc:
        status = type(exc).__name__
    row = dict(model=model, seconds=round(time.monotonic()-start, 3), passed=passed, status=status, calls=trial.calls)
    write_once(WORK / f"probe-{MODELS.index(model)}.json", row)
    print(model, status, row["seconds"], [c["http"] for c in trial.calls], flush=True)
    return row


def finalists(rows):
    require([r["model"] for r in rows] == list(MODELS), "incomplete probe set")
    valid = sorted((r for r in rows[1:] if r["passed"]), key=lambda r: (r["seconds"], r["model"]))
    return [MODELS[0], *[r["model"] for r in valid[:2]]]


def settings():
    app = sha256()
    for f in sorted((ROOT / "app").rglob("*.py")):
        app.update(f.relative_to(ROOT).as_posix().encode())
        app.update(f.read_bytes())
    return dict(models=list(MODELS), ids=list(IDS), registration=digest(REG), script=digest(Path(__file__)),
                app=app.hexdigest(), dataset=digest(DATA), catalog=CATALOG,
                config=digest(ROOT / "config.yaml"), probe=sha256(PROBE.encode()).hexdigest())


def run_group(cfg, retriever, selected, tasks, index):
    from app.loop.engine import Engine

    model = selected[index]
    for turn in range(len(IDS)):
        if (WORK / "pause").exists():
            break
        key = IDS[(turn + index) % len(IDS)]
        task = tasks[key]
        trial = Trial(cfg, model, False)
        engine = Engine(replace(cfg, llm=replace(cfg.llm, model=model)), retriever=retriever, driver=trial)
        events = []
        start = time.monotonic()
        ids, status = [], "unknown"
        try:
            with private_evaluation():
                response = engine.run(task["question"], on_event=events.append, trace_source="eval", trace_kind="eval")
            status = response.status
            if status == "passed":
                ids = sorted({c.article_id for c in response.citations})
        except StopTrial as exc:
            status = str(exc)
        except Exception as exc:
            status = type(exc).__name__
        expected = set(task["gold_articles"])
        matched = len(expected.intersection(ids))
        record = dict(id=key, model=model, status=status, gold=len(expected), hits=matched, cited=len(ids),
                      citations=ids, searches=sum(e["event"] == "search" for e in events),
                      checks=[e["step"] for e in events if e["event"] == "verify"],
                      seconds=round(time.monotonic()-start, 3), calls=trial.calls)
        write_once(WORK / f"qa-{index}-{key}.json", record)
        print(index, key, status, matched, len(expected), len(trial.calls), flush=True)


def run(args):
    cfg = configure()
    meta = settings()
    if not args.probe and not args.run:
        print("preflight ok", len(MODELS), meta["app"][:12])
        return
    require(not (WORK / "pause").exists(), "paused")
    lock = WORK / "settings.json"
    if args.probe:
        write_once(lock, meta)
        with guard():
            first = probe_one(cfg, MODELS[0])
            require(first["calls"] and first["calls"][0]["http"] == 200, "service not confirmed")
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(lambda m: probe_one(cfg, m), MODELS[1:]))
        return
    require(json.loads(lock.read_bytes()) == meta, "screen changed")
    from app.retrieval.hybrid import Retriever
    from app.security.pii import mask
    from scripts.start_optimized import probe
    tasks = {q["id"]: q for q in map(json.loads, DATA.read_bytes().splitlines()) if q["id"] in IDS}
    require(set(tasks) == set(IDS) and all(not q.get("turns") and not mask(q["question"])[1]
            and q["gold_articles"] for q in tasks.values()), "unexpected tasks")
    selected = finalists([json.loads((WORK / f"probe-{i}.json").read_bytes()) for i in range(len(MODELS))])
    retriever = Retriever(cfg)
    probe(retriever, cfg.retrieval.top_k)
    write_once(WORK / "selection.json", selected)
    print("selected", selected, flush=True)
    with guard(), ThreadPoolExecutor(max_workers=len(selected)) as pool:
        list(pool.map(lambda i: run_group(cfg, retriever, selected, tasks, i), range(len(selected))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--probe", action="store_true")
    group.add_argument("--run", action="store_true")
    run(parser.parse_args())
