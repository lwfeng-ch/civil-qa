"""Single active evaluation, with a durable boundary between questions."""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
import time
from contextlib import suppress
from dataclasses import asdict
from uuid import uuid4

from .api import runtime
from .eval import EXPERIMENT_OPTIONS, evaluate_item, experiment_flags
from .eval_analysis import check_service, check_retrieval
from .eval_health import combine_health, search_health
from .eval_report import aggregate, render
from .eval_store import ACTIVE, RESUMABLE, Problem, Store, conflict, encode, run_view, version
from .guard.breaker import Breaker, BreakerDriver
from .judge import must_not_kind
from .loop.driver import FakeDriver, build_driver
from .loop.engine import Engine
from .observe.context import private_evaluation
from .retrieval.hybrid import Retriever
from .security.pii import mask

EVAL_LOCK = threading.Lock()
MODES = ("auto", "normal", "fabricate", "repealed", "no_answer")
EVENTS = {
    "start": (),
    "intent": ("top_domain", "route", "confidence", "chapters", "explicit_articles", "procedural"),
    "blocked": ("reason",),
    "decision": ("tool", "valid", "turn"),
    "decision_invalid": ("turn", "n"),
    "decision_transport_error": ("turn", "n"),
    "search": ("turn", "query", "hits", "sources"),
    "search_rejected": ("reason", "query", "tool"),
    "evidence_delta": ("new", "no_progress_rounds"),
    "observation": ("new", "total", "kept", "dropped", "rank_first"),
    "gate_triggered": ("gate", "turn", "attempts"),
    "force_answer": ("tool", "valid", "attempt"),
    "verify": ("attempt", "forced", "step", "status", "citations", "checks"),
    "final": ("status", "tokens", "rounds", "gate"),
}


def safe(value):
    if isinstance(value, str):
        return mask(value)[0]
    if isinstance(value, list):
        return [safe(v) for v in value if isinstance(v, (str, int, float))]
    if isinstance(value, (int, float, bool)):
        return value
    return None


class Capture:
    """Keep separate, ordered event streams for each actual call to Engine.run."""

    def __init__(self, factory):
        self.factory = factory
        self.engine = None
        self.turns = []

    def run(self, question, **kwargs):
        turn = dict(
            index=len(self.turns) + 1,
            question=mask(question)[0],
            trace_id=str(uuid4()),
            events=[],
            missing=[],
            answer=None,
            citations=[],
            status="error",
            rounds=None,
            tokens=None,
            elapsed=None,
        )
        self.turns.append(turn)

        def collect(event):
            kind = event.get("event")
            if kind not in EVENTS:
                return
            fields = {key: safe(event[key]) for key in EVENTS[kind] if key in event}
            if kind in {"decision", "force_answer"} and event.get("repair_layer") == "answer_shape":
                fields["repair_layer"] = "answer_shape"
            if kind == "search":
                fields.update(search_health(event.get("retrieval")))
            if kind == "intent" and "domains" in event:
                fields["domains"] = [
                    safe(d["name"]) for d in event["domains"] if isinstance(d, dict) and isinstance(d.get("name"), str)
                ]
            if kind == "decision" and fields.get("tool") == "submit_plan":
                for key in ("queries", "query"):
                    if key in (event.get("args") or {}):
                        fields[key] = safe(event["args"][key])
            turn["events"].append(dict(event=kind, seq=event.get("seq"), ts=event.get("ts"), fields=fields))

        try:
            if self.engine is None:
                self.engine = self.factory()
            res = self.engine.run(question, on_event=collect, **kwargs)
            turn.update(
                answer=mask(res.answer or "")[0],
                citations=[c.article_id for c in res.citations],
                status=res.status,
                rounds=res.rounds,
                tokens=res.tokens,
                elapsed=res.elapsed_s,
            )
            return res
        finally:
            if turn["answer"] is None:
                turn["missing"].append("未取得回答")
            events = turn["events"]
            # The scope guard returns immediately after blocked, without a final event.
            blocked = turn["status"] == "blocked" and any(e["event"] == "blocked" for e in events)
            if not events:
                turn["missing"].append("未采集到过程")
            elif not blocked and not any(e["event"] == "final" for e in events):
                turn["missing"].append("未产生 final 事件")
            statuses = [e["fields"]["retrieval_status"] for e in events if e["event"] == "search"]
            if turn["missing"] or turn["status"] == "error":
                statuses.append("unknown")
            turn["retrieval_status"] = combine_health(statuses)


def execution_config(mode):
    with runtime.config_lock():
        cfg = copy.deepcopy(runtime.cfg())
    if mode != "auto":
        cfg.llm.provider = "fake"
        cfg.llm.fake_mode = mode
    if cfg.llm.provider != "fake":
        check_service(cfg)
    check_retrieval(cfg)
    public = {}
    for section in ("llm", "retrieval", "loop", "verify", "nvidia"):
        public[section] = {k: v for k, v in vars(getattr(cfg, section)).items() if "key" not in k and "secret" not in k}
    flags = experiment_flags()
    if any(flags[k] for k in EXPERIMENT_OPTIONS):
        public["experiment_flags"] = flags
    return cfg, version(public)


class Workbench:
    def __init__(self):
        self.store = Store()
        self.closing = threading.Event()
        self.control = threading.RLock()
        self.changed = threading.Condition()
        self.thread = None
        self.analyzing = set()
        self._pending_interrupt = None

    def notify(self):
        with self.changed:
            self.changed.notify_all()

    def recover(self):
        """Keep the execution lock until the failed attempt has a durable checkpoint."""
        with self.control:
            if self._pending_interrupt is None:
                return
            try:
                self._interrupt(*self._pending_interrupt)
            except (OSError, sqlite3.Error):
                return
            self._pending_interrupt = None
            EVAL_LOCK.release()
            self.notify()

    def _finish(self, run, error):
        with self.control:
            if error:
                self._pending_interrupt = ({"id": run["id"], "attempt": run["attempt"]}, error)
                self.recover()
            else:
                EVAL_LOCK.release()
            self.notify()

    def shutdown(self):
        with self.control:
            self.closing.set()
        self.notify()
        if self.thread:
            self.thread.join()
        with self.control:
            self.recover()
            self.store.close()
            if self._pending_interrupt is not None:
                # The next lease holder recovers active rows before taking work.
                self._pending_interrupt = None
                EVAL_LOCK.release()

    def start(self, uid, sid, digest, mode, request_id):
        with self.control:
            self.recover()
            with self.store.db(True) as c:
                old = c.execute(
                    "SELECT * FROM eval_runs WHERE creator_id=? AND request_id=?", (uid, request_id)
                ).fetchone()
                if old:
                    if (sid, digest, mode) != (old["set_id"], old["version"], old["mode"]):
                        raise conflict("请求号已用于其他启动")
                    return run_view(old), False
                meta, items = self.store.dataset(c, uid, sid)
                if not items or digest != meta["version"]:
                    raise conflict("测试集已更新或为空，请刷新", "set_changed")
                if mode not in MODES:
                    raise Problem(400, "mode", "请选择已有评测方式")
                self._acquire()
                try:
                    cfg, profile = execution_config(mode)
                    fake = cfg.llm.provider == "fake"
                    rid = str(uuid4())
                    kind = must_not_kind(items)
                    now = time.time()
                    c.execute(
                        """INSERT INTO eval_runs(id,creator_id,request_id,set_id,set_name,version,items_json,mode,driver,model,
                        profile_hash,must_not_kind,total,started_at,updated_at,summary_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            rid,
                            uid,
                            request_id,
                            sid,
                            meta["name"],
                            digest,
                            encode(items),
                            mode,
                            "fake" if fake else "real",
                            getattr(cfg.llm, "fake_mode", "normal") if fake else cfg.llm.model,
                            profile,
                            kind,
                            len(items),
                            now,
                            now,
                            encode(aggregate([], mode, kind)),
                        ),
                    )
                    run = self.store.owned(c, uid, rid)
                    c.commit()
                except BaseException:
                    EVAL_LOCK.release()
                    raise
            self._spawn(run)
            return run_view(run), True

    def _acquire(self):
        if self.closing.is_set() or not EVAL_LOCK.acquire(False):
            raise conflict("评测服务忙碌，请稍后再试", "busy")

    def resume(self, uid, rid, attempt):
        with self.control:
            self.recover()
            with self.store.db(True) as c:
                r = self.store.owned(c, uid, rid)
                if r["status"] not in RESUMABLE or r["attempt"] != attempt:
                    raise conflict()
                self._acquire()
                try:
                    count = c.execute("SELECT count(*) FROM eval_rows WHERE run_id=?", (rid,)).fetchone()[0]
                    if count < r["total"]:
                        try:
                            _, profile = execution_config(r["mode"])
                        except Problem:
                            profile = None
                        if profile != r["profile_hash"]:
                            raise conflict("请先恢复原模型和运行配置", "profile_changed")
                    c.execute(
                        "UPDATE eval_runs SET status='running',attempt=attempt+1,error_code=NULL,updated_at=? WHERE id=? AND attempt=?",
                        (time.time(), rid, attempt),
                    )
                    run = self.store.owned(c, uid, rid)
                    c.commit()
                except BaseException:
                    EVAL_LOCK.release()
                    raise
            self._spawn(run)
            return run_view(run)

    def stop(self, uid, rid, attempt):
        with self.control, self.store.db(True) as c:
            run = self.store.owned(c, uid, rid)
            if run["attempt"] != attempt or run["status"] not in (*ACTIVE, "stopped"):
                raise conflict()
            c.execute("UPDATE eval_runs SET status='stopping' WHERE id=? AND status='running'", (rid,))
            return run_view(self.store.owned(c, uid, rid))

    def _spawn(self, run):
        try:
            self.thread = threading.Thread(target=self._execute, args=(run,), daemon=True, name="evaluation")
            self.thread.start()
        except Exception:
            self.thread = None
            self._finish(run, "thread_start")
            raise Problem(503, "thread_start", "启动失败，可以续跑") from None

    def _interrupt(self, r, code):
        with self.store.db(True) as c:
            c.execute(
                "UPDATE eval_runs SET status='interrupted',current_position=NULL,error_code=?,updated_at=? WHERE id=? AND attempt=? AND status IN ('running','stopping')",
                (code, time.time(), r["id"], r["attempt"]),
            )

    def _execute(self, r):
        started = time.monotonic()
        finished = threading.Event()

        def elapsed():
            return round(r["elapsed_s"] + time.monotonic() - started, 3)

        def heartbeat():
            while not finished.wait(2):
                with suppress(Exception), self.store.db(True) as c:
                    c.execute(
                        "UPDATE eval_runs SET elapsed_s=?,updated_at=? WHERE id=? AND attempt=? AND status IN ('running','stopping')",
                        (elapsed(), time.time(), r["id"], r["attempt"]),
                    )
                self.notify()

        timer = threading.Thread(target=heartbeat, daemon=True)
        error = None
        try:
            timer.start()
            with private_evaluation():
                self._process(r, elapsed)
        except Exception as exc:
            error = exc.detail["code"] if isinstance(exc, Problem) else "storage_or_execution"
        finally:
            finished.set()
            if timer.is_alive():
                timer.join()
            self._finish(r, error)

    def _process(self, r, elapsed):
        uid, rid, mode = r["creator_id"], r["id"], r["mode"]
        with self.store.db() as c:
            records = self.store.records(c, rid)
        done = {row["position"] for row, _ in records}
        retriever = breaker = None
        for position, item in enumerate(json.loads(r["items_json"]), 1):
            if position in done:
                continue
            with self.control, self.store.db(True) as c:
                current = self.store.owned(c, uid, rid)
                if current["attempt"] != r["attempt"] or current["status"] not in ACTIVE:
                    return
                if current["status"] == "stopping" or self.closing.is_set():
                    state = "stopped" if current["status"] == "stopping" else "interrupted"
                    c.execute(
                        "UPDATE eval_runs SET status=?,current_position=NULL,elapsed_s=?,updated_at=? WHERE id=?",
                        (state, elapsed(), time.time(), rid),
                    )
                    return
                c.execute(
                    "UPDATE eval_runs SET current_position=?,updated_at=? WHERE id=?", (position, time.time(), rid)
                )
            self.notify()
            cfg, profile = execution_config(mode)
            if profile != r["profile_hash"]:
                raise conflict("执行配置变化", "profile_changed")

            def factory(cfg=cfg):
                nonlocal retriever, breaker
                if retriever is None:
                    retriever = Retriever(cfg)
                driver = build_driver(cfg) if mode == "auto" else FakeDriver(mode=mode)
                if mode == "auto" and cfg.guard.enabled:
                    if breaker is None:
                        breaker = Breaker(cfg.guard.breaker_failures, cfg.guard.breaker_cooldown_s)
                    driver = BreakerDriver(driver, breaker)
                return Engine(cfg, retriever=retriever, driver=driver)

            capture = Capture(factory)
            row, jr = evaluate_item(item, capture, r["must_not_kind"], "logs", False)
            row.update(
                position=position,
                level=item.get("level"),
                multi=bool(item.get("turns")),
                answer=mask(row["answer"] or "")[0],
                trace_ids=[t["trace_id"] for t in capture.turns],
            )
            for q in (item.get("turns") or [])[len(capture.turns) :]:
                capture.turns.append(
                    dict(
                        index=len(capture.turns) + 1,
                        question=q,
                        events=[],
                        trace_id=None,
                        missing=["本轮未执行"],
                        retrieval_status="unknown",
                    )
                )
            statuses = [t["retrieval_status"] for t in capture.turns]
            row["retrieval_health"] = combine_health(statuses) if statuses else "unknown"
            if row["retrieval_health"] == "disabled":
                # 记录实际关闭的检索层。同一道题的开关若发生变化，不能视为同条件。
                layers = {
                    tuple(layer for layer in ("vector", "rerank") if event["fields"][layer + "_status"] == "disabled")
                    for turn in capture.turns for event in turn["events"] if event["event"] == "search"
                }
                row["disabled_layers"] = list(layers.pop()) if len(layers) == 1 else []
            judge = asdict(jr)
            records.append((row, judge))
            summary = aggregate(records, mode, r["must_not_kind"])
            with self.store.db(True) as c:
                c.execute(
                    "INSERT INTO eval_rows VALUES(?,?,?,?,?,?)",
                    (rid, position, row["id"], encode(row), encode(judge), encode(capture.turns)),
                )
                updated = c.execute(
                    "UPDATE eval_runs SET current_position=NULL,done=?,summary_json=?,elapsed_s=?,updated_at=? WHERE id=? AND attempt=? AND status IN ('running','stopping')",
                    (len(records), encode(summary), elapsed(), time.time(), rid, r["attempt"]),
                )
                if updated.rowcount != 1:
                    raise conflict()
            self.notify()
        final = self.store.run(uid, rid)
        markdown = render(final, json.loads(final["summary_json"]), [row for row, _ in records])
        self.store.publish_report(uid, rid, markdown)
