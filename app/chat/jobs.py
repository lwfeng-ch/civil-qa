"""Single-process, owner-scoped chat jobs. Replaying a stream never starts model work."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import re
import threading
import time
import uuid


class Cancelled(Exception):
    """A cancellation received between two pieces of engine work."""


TERMINAL = frozenset({"completed", "failed", "cancelled"})
_current: ContextVar[Job | None] = ContextVar("chat_job", default=None)


@contextmanager
def active_job(job):
    token = _current.set(job)
    try:
        yield
    finally:
        _current.reset(token)


def checkpoint(tokens: int = 0):
    job = _current.get()
    if job is not None:
        job.tokens = max(tokens, job.tokens)
        if job.stop.is_set():
            raise Cancelled("用户已取消")


def wait_retry(seconds: float):
    job = _current.get()
    if job is None:
        time.sleep(seconds)
    elif job.stop.wait(seconds):
        raise Cancelled("用户已取消")


@dataclass
class Job:
    owner: str
    request_id: str
    fingerprint: str
    session_id: str
    question: str = field(default="", repr=False)
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "queued"
    engine_status: str | None = None
    answer_status: str | None = None
    message_id: int | None = None
    trace_id: str = ""
    tokens: int = 0
    error: dict | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    ack_at: float | None = None
    result: dict | None = field(default=None, repr=False)
    events: list[str] = field(default_factory=list, repr=False)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    stop: threading.Event = field(default_factory=threading.Event, repr=False)
    retrieved: set[str] | None = field(default=None, repr=False)
    kept: set[str] | None = field(default=None, repr=False)
    cited: int | None = None
    retries: int | None = None
    reasons: set[str] = field(default_factory=set, repr=False)

    def __post_init__(self):
        self.emit("start", session_id=self.session_id, job_id=self.job_id)

    def record(self, rec):
        """Count distinct article IDs per turn, irrespective of provider or retrieval round."""
        name = rec.get("event")
        with self.lock:
            if name == "search" and isinstance(rec.get("hits"), list):
                self.retrieved = (self.retrieved or set()).union(rec["hits"])
            elif name == "observation" and isinstance(rec.get("kept"), list):
                self.kept = (self.kept or set()).union(rec["kept"])
            elif name == "verify":
                retry = rec.get("status") == "retry"
                self.retries = (self.retries or 0) + int(retry)
                if retry and re.fullmatch(r"[a-z0-9_]{1,64}", rec.get("step") or ""):
                    self.reasons.add(rec["step"])

    def _evidence(self):
        if self.retrieved is None and self.kept is None and self.retries is None:
            return None
        return dict(retrieved=len(self.retrieved) if self.retrieved is not None else None,
                    kept=len(self.kept) if self.kept is not None else None,
                    cited=self.cited, verify_retries=self.retries, reasons=sorted(self.reasons))

    def emit(self, kind: str, **data):
        with self.lock:
            # Suppress surplus diagnostic events, never truncate a final result or an error.
            if kind == "event" and (len(self.events) >= 128 or self.stop.is_set()):
                return
            seq = len(self.events) + 1
            body = json.dumps(dict(type=kind, seq=seq, **data), ensure_ascii=False)
            if kind == "event" and len(body) > 8192:
                return
            self.events.append(f"id: {seq}\ndata: {body}\n\n")
            self.updated_at = time.time()

    def snapshot(self, *, include_result=False):
        with self.lock:
            state = dict(job_id=self.job_id, request_id=self.request_id, session_id=self.session_id,
                         status=self.status, engine_status=self.engine_status, answer_status=self.answer_status,
                         trace_id=self.trace_id, message_id=self.message_id, last_seq=len(self.events),
                         stored=self.message_id is not None, delivered=self.ack_at is not None,
                         created_at=self.created_at, updated_at=self.updated_at, ended_at=self.ended_at,
                         ack_at=self.ack_at, error=self.error, evidence=self._evidence())
            if include_result:
                state["result"] = self.result
                state["question"] = self.question
            return state

    def cancel(self):
        with self.lock:
            if self.status not in TERMINAL:
                self.stop.set()
                self.status = "cancelling"
                self.updated_at = time.time()
            return self.snapshot()

    def failure(self, code: str = "failed", message: str = "本次作答未完成，请稍后重试"):
        with self.lock:
            if self.status in TERMINAL:
                return
            if self.stop.is_set():
                code, message = "cancelled", "已停止生成"
            self.status = "cancelled" if code == "cancelled" else "failed"
            self.error = dict(code=code, message=message)
            self.ended_at = time.time()
            self.emit("error", **self.error)

    async def stream(self, after: int):
        # Poll asynchronously so idle subscribers do not consume a worker thread each.
        heartbeat = time.monotonic()
        while True:
            with self.lock:
                batch = self.events[after:]
                finished = self.status in TERMINAL
            for frame in batch:
                yield frame
            after += len(batch)
            if finished:
                yield "event: done\ndata: {}\n\n"
                return
            if time.monotonic() - heartbeat >= 15:
                yield ": ping\n\n"
                heartbeat = time.monotonic()
            await asyncio.sleep(.12)


class Registry:
    """Keep bounded replay data. A compact tombstone prevents evicted requests from running twice."""

    def __init__(self, capacity=128, ttl=900, max_active=32):
        self.capacity = capacity
        self.ttl = ttl
        self.max_active = max_active
        self.lock = threading.RLock()
        self.jobs: dict[str, Job] = {}
        self.expired: dict[tuple[str, str], float] = {}

    def remove(self, job: Job):
        self.jobs.pop(job.job_id, None)
        self.expired[(job.owner, job.request_id)] = time.monotonic()
        if len(self.expired) > self.capacity * 8:
            del self.expired[next(iter(self.expired))]

    def sweep(self):
        now = time.time()
        for job in list(self.jobs.values()):
            if job.ended_at is not None and now - job.ended_at >= self.ttl:
                self.remove(job)
        for key, expired in list(self.expired.items()):
            if time.monotonic() - expired >= self.ttl:
                del self.expired[key]

    def reserve_slot(self):
        if sum(j.status not in TERMINAL for j in self.jobs.values()) >= self.max_active:
            return False
        if len(self.jobs) >= self.capacity:
            finished = [j for j in self.jobs.values() if j.status in TERMINAL]
            if not finished:
                return False
            self.remove(min(finished, key=lambda j: j.ended_at or j.created_at))
        return True

    def running(self, sid):
        return any(j.session_id == sid and j.status not in TERMINAL for j in self.jobs.values())
