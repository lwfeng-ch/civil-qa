"""观测存储：trace / span / event 三张表，独立 SQLite。

为什么单独一个库而不是塞进 sessions.db：
  - 会话库是「业务事实」（谁问了什么、答了什么），观测库是「运行事实」（调了哪些外部接口、
    每步耗时与输入输出）。两者生命周期不同：会话要长期保留，观测数据可以按天清理。
  - 观测写入量比会话高两个数量级（每个 span 一行），分开后进程崩溃或观测写失败
    也不会污染业务数据。

写入策略：
  - 所有写入失败都向上抛出，由调用方（上下文管理器）吞掉并降级为 no-op，
    绝不能让「记日志失败」变成「问答失败」。
  - 每个线程一条连接（FastAPI 同步端点跑在线程池里），WAL 模式保证读写不互斥。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from ..db.migrate import migrate

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS obs_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS obs_traces (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL DEFAULT '',
    kind           TEXT NOT NULL DEFAULT 'qa',
    status         TEXT NOT NULL DEFAULT 'running',
    session_id     TEXT,
    question       TEXT,
    answer         TEXT,
    model          TEXT,
    provider       TEXT,
    started_at     REAL NOT NULL,
    ended_at       REAL,
    latency_ms     INTEGER NOT NULL DEFAULT 0,
    rounds         INTEGER NOT NULL DEFAULT 0,
    attempts       INTEGER NOT NULL DEFAULT 0,
    tokens         INTEGER NOT NULL DEFAULT 0,
    tokens_in      INTEGER NOT NULL DEFAULT 0,
    tokens_out     INTEGER NOT NULL DEFAULT 0,
    citations      INTEGER NOT NULL DEFAULT 0,
    external_calls INTEGER NOT NULL DEFAULT 0,
    errors         INTEGER NOT NULL DEFAULT 0,
    gate           TEXT,
    error          TEXT,
    checks         TEXT,
    tags           TEXT,
    meta           TEXT
);
CREATE INDEX IF NOT EXISTS idx_traces_started ON obs_traces(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_traces_kind ON obs_traces(kind, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_traces_status ON obs_traces(status);
CREATE INDEX IF NOT EXISTS idx_traces_session ON obs_traces(session_id, started_at DESC);

CREATE TABLE IF NOT EXISTS obs_spans (
    id             TEXT PRIMARY KEY,
    trace_id       TEXT NOT NULL,
    parent_id      TEXT,
    seq            INTEGER NOT NULL DEFAULT 0,
    depth          INTEGER NOT NULL DEFAULT 0,
    type           TEXT NOT NULL DEFAULT 'span',
    name           TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'ok',
    provider       TEXT,
    model          TEXT,
    endpoint       TEXT,
    method         TEXT,
    status_code    INTEGER,
    started_at     REAL,
    ended_at       REAL,
    latency_ms     INTEGER NOT NULL DEFAULT 0,
    input_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens  INTEGER NOT NULL DEFAULT 0,
    request        TEXT,
    response       TEXT,
    request_chars  INTEGER NOT NULL DEFAULT 0,
    response_chars INTEGER NOT NULL DEFAULT 0,
    truncated      INTEGER NOT NULL DEFAULT 0,
    error          TEXT,
    meta           TEXT
);
CREATE INDEX IF NOT EXISTS idx_spans_trace ON obs_spans(trace_id, started_at);
CREATE INDEX IF NOT EXISTS idx_spans_type ON obs_spans(type, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_spans_status ON obs_spans(status);

CREATE TABLE IF NOT EXISTS obs_events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    ts       REAL NOT NULL DEFAULT 0,
    seq      INTEGER NOT NULL DEFAULT 0,
    event    TEXT NOT NULL,
    payload  TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_trace ON obs_events(trace_id, seq);
"""

# v1 的版本号写死为 1，不要引用 SCHEMA_VERSION：
# 将来把 SCHEMA_VERSION 提到 2 时，v1 这一段的历史版本号不能被一起改掉。
# 升级依据是 PRAGMA user_version；SCHEMA_VERSION 只是对外展示值，两者需同步。
OBS_MIGRATIONS: list = [(1, SCHEMA)]

# 只允许按列名更新这些字段，避免调用方传入任意键拼进 SQL
_TRACE_UPDATABLE = {
    "name", "kind", "status", "session_id", "question", "answer", "model", "provider",
    "ended_at", "latency_ms", "rounds", "attempts", "tokens", "tokens_in", "tokens_out",
    "citations", "external_calls", "errors", "gate", "error", "checks", "tags", "meta",
}
_SPAN_UPDATABLE = {
    "status", "ended_at", "latency_ms", "input_tokens", "output_tokens", "request",
    "response", "request_chars", "response_chars", "truncated", "error", "meta",
    "status_code", "model", "provider", "endpoint", "method", "name", "type",
}

_SENSITIVE_KEYS = {
    "api_key", "apikey", "authorization", "auth", "password", "passwd", "secret",
    "access_token", "refresh_token", "cookie", "set-cookie", "x-api-key", "token",
}


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def redact(value: Any) -> Any:
    """递归抹掉密钥类字段。

    只按「整键名」匹配，不做子串匹配——`max_tokens` 不是密钥，
    用 contains('token') 判断会把正常参数也打码。
    """
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if isinstance(k, str) and k.strip().lower() in _SENSITIVE_KEYS:
                out[k] = "***"
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def summarize_payload(payload: Any, kind: str) -> Any:
    """按调用类型压缩落库内容。

    embedding 的响应是 4096 维浮点向量，原始存下来单次就上 MB，且对排障没有任何价值；
    这里只留条数、维度与首几维，用于确认「维度对不对、条数够不够」。
    """
    if kind != "embedding" or not isinstance(payload, dict):
        return payload
    rows = payload.get("data") or []
    first = rows[0].get("embedding") if rows and isinstance(rows[0], dict) else None
    return {
        "object": payload.get("object"),
        "model": payload.get("model"),
        "usage": payload.get("usage"),
        "vector_count": len(rows),
        "dim": len(first or []),
        "preview": list(first or [])[:5],
        "_note": "向量原始值未落库（体积大且无排障价值），仅保留摘要",
    }


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


class ObsStore:
    """一个观测库实例。路径固定，按线程持有连接。"""

    def __init__(self, path: str | Path, max_body_chars: int = 20000, record_payload: bool = True) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 下限 200 字符：低于这个量级存下来也看不出问题出在哪，不如直接截断
        self.max_body_chars = max(200, int(max_body_chars or 20000))
        self.record_payload = bool(record_payload)
        self._local = threading.local()
        self.init_schema()

    # ---------------- 基础 ----------------

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=15.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=15000")
            self._local.conn = conn
        return conn

    def init_schema(self) -> None:
        conn = self._conn()
        migrate(conn, "observability", OBS_MIGRATIONS, backup_dir=self.path.parent / "backups")
        conn.execute(
            "INSERT INTO obs_meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def _cap(self, text: str) -> tuple[str, int, bool]:
        n = len(text)
        limit = self.max_body_chars
        if n > limit:
            return text[:limit] + f"\n…[已截断 {n - limit} 字符]", n, True
        return text, n, False

    # ---------------- 写入：trace ----------------

    def start_trace(
        self,
        name: str,
        kind: str = "qa",
        session_id: str | None = None,
        question: str | None = None,
        model: str = "",
        provider: str = "",
        meta: dict | None = None,
        tags: dict | None = None,
    ) -> str:
        tid = new_id("tr")
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO obs_traces
                   (id, name, kind, status, session_id, question, model, provider,
                    started_at, meta, tags)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    tid, name, kind, "running", session_id, question, model, provider,
                    time.time(), _dumps(meta or {}), _dumps(tags or {}),
                ),
            )
        return tid

    def update_trace(self, trace_id: str, **fields: Any) -> None:
        if not trace_id:
            return
        sets, params = [], []
        for key, value in fields.items():
            if key not in _TRACE_UPDATABLE:
                continue
            sets.append(f"{key}=?")
            params.append(_dumps(value) if key in {"checks", "tags", "meta"} and value is not None else value)
        if not sets:
            return
        params.append(trace_id)
        with self._conn() as conn:
            conn.execute(f"UPDATE obs_traces SET {', '.join(sets)} WHERE id=?", params)

    def finish_trace(self, trace_id: str, status: str = "ok", **fields: Any) -> None:
        if not trace_id:
            return
        row = self._conn().execute(
            "SELECT started_at FROM obs_traces WHERE id=?", (trace_id,)
        ).fetchone()
        if row is None:
            return
        ended = time.time()
        self.update_trace(
            trace_id,
            status=status,
            ended_at=ended,
            latency_ms=int(max(0.0, ended - float(row["started_at"])) * 1000),
            **fields,
        )

    def bump_trace(
        self,
        trace_id: str,
        *,
        tokens_in: int = 0,
        tokens_out: int = 0,
        external_calls: int = 0,
        errors: int = 0,
    ) -> None:
        if not trace_id:
            return
        with self._conn() as conn:
            conn.execute(
                """UPDATE obs_traces
                   SET tokens_in = tokens_in + ?, tokens_out = tokens_out + ?,
                       external_calls = external_calls + ?, errors = errors + ?
                   WHERE id = ?""",
                (int(tokens_in), int(tokens_out), int(external_calls), int(errors), trace_id),
            )

    # ---------------- 写入：span ----------------

    def start_span(
        self,
        trace_id: str,
        name: str,
        *,
        type: str = "span",
        parent_id: str | None = None,
        depth: int = 0,
        provider: str = "",
        model: str = "",
        endpoint: str = "",
        method: str = "",
        request: Any = None,
        meta: dict | None = None,
    ) -> str:
        sid = new_id("sp")
        req_text, req_chars, truncated = ("", 0, False)
        if request is not None and self.record_payload:
            req_text, req_chars, truncated = self._cap(_dumps(redact(request)))
        with self._conn() as conn:
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS s FROM obs_spans WHERE trace_id=?",
                (trace_id,),
            ).fetchone()["s"]
            conn.execute(
                """INSERT INTO obs_spans
                   (id, trace_id, parent_id, seq, depth, type, name, status, provider, model,
                    endpoint, method, started_at, request, request_chars, truncated, meta)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    sid, trace_id, parent_id, int(seq), int(depth), type, name, "running",
                    provider, model, endpoint, method, time.time(), req_text, req_chars,
                    int(truncated), _dumps(meta or {}),
                ),
            )
        return sid

    def finish_span(
        self,
        span_id: str,
        *,
        status: str = "ok",
        response: Any = None,
        status_code: int | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        error: str = "",
        meta: dict | None = None,
    ) -> None:
        if not span_id:
            return
        conn = self._conn()
        row = conn.execute("SELECT started_at FROM obs_spans WHERE id=?", (span_id,)).fetchone()
        if row is None:
            return
        ended = time.time()
        fields: dict[str, Any] = {
            "status": status,
            "ended_at": ended,
            "latency_ms": int(max(0.0, ended - float(row["started_at"])) * 1000),
            "status_code": status_code,
            "input_tokens": int(input_tokens or 0),
            "output_tokens": int(output_tokens or 0),
            "error": error,
        }
        if response is not None and self.record_payload:
            text, chars, truncated = self._cap(_dumps(response))
            fields.update(response=text, response_chars=chars, truncated=int(truncated))
        if meta:
            fields["meta"] = _dumps(meta)
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._conn() as c:
            c.execute(f"UPDATE obs_spans SET {sets} WHERE id=?", list(fields.values()) + [span_id])

    def update_span(self, span_id: str, **fields: Any) -> None:
        if not span_id:
            return
        sets, params = [], []
        for key, value in fields.items():
            if key not in _SPAN_UPDATABLE:
                continue
            sets.append(f"{key}=?")
            params.append(_dumps(value) if key == "meta" and value is not None else value)
        if not sets:
            return
        params.append(span_id)
        with self._conn() as conn:
            conn.execute(f"UPDATE obs_spans SET {', '.join(sets)} WHERE id=?", params)

    # ---------------- 写入：event ----------------

    def add_event(self, trace_id: str, event: str, payload: Any = None, ts: float = 0.0, seq: int = 0) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO obs_events(trace_id, ts, seq, event, payload) VALUES (?,?,?,?,?)",
                (trace_id, float(ts or 0.0), int(seq or 0), event, _dumps(payload or {})),
            )

    # ---------------- 读取 ----------------

    @staticmethod
    def _row(row: sqlite3.Row | None, json_cols: tuple[str, ...] = ()) -> dict | None:
        if row is None:
            return None
        out = dict(row)
        for col in json_cols:
            if out.get(col):
                try:
                    out[col] = json.loads(out[col])
                except (TypeError, json.JSONDecodeError):
                    pass
        return out

    def list_traces(
        self,
        *,
        kind: str = "",
        status: str = "",
        q: str = "",
        since: float | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        where, params = ["1=1"], []
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if status:
            where.append("status = ?")
            params.append(status)
        if q:
            where.append("(id LIKE ? OR session_id LIKE ? OR question LIKE ? OR name LIKE ?)")
            like = f"%{q}%"
            params += [like, like, like, like]
        if since:
            where.append("started_at >= ?")
            params.append(float(since))
        clause = " AND ".join(where)
        conn = self._conn()
        total = conn.execute(f"SELECT COUNT(*) c FROM obs_traces WHERE {clause}", params).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT id, name, kind, status, session_id, question, model, provider,
                       started_at, ended_at, latency_ms, rounds, attempts, tokens,
                       tokens_in, tokens_out, citations, external_calls, errors, gate, error
                FROM obs_traces WHERE {clause}
                ORDER BY started_at DESC LIMIT ? OFFSET ?""",
            params + [max(1, min(limit, 200)), max(0, offset)],
        ).fetchall()
        return {"total": total, "items": [dict(r) for r in rows]}

    def get_trace(self, trace_id: str) -> dict | None:
        row = self._conn().execute(
            "SELECT * FROM obs_traces WHERE id=?", (trace_id,)
        ).fetchone()
        out = self._row(row, ("tags", "meta", "checks"))
        if out is None:
            return None
        spans = self._conn().execute(
            "SELECT * FROM obs_spans WHERE trace_id=? ORDER BY seq", (trace_id,)
        ).fetchall()
        out["spans"] = [self._row(s, ("meta",)) for s in spans]
        events = self._conn().execute(
            "SELECT ts, seq, event, payload FROM obs_events WHERE trace_id=? ORDER BY seq",
            (trace_id,),
        ).fetchall()
        out["events"] = [self._row(e, ("payload",)) for e in events]
        return out

    def list_calls(
        self,
        *,
        type: str = "",
        status: str = "",
        q: str = "",
        since: float | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        where = ["s.type IN ('generation','embedding','rerank')"]
        params: list[Any] = []
        if type:
            where.append("s.type = ?")
            params.append(type)
        if status:
            where.append("s.status = ?")
            params.append(status)
        if q:
            where.append("(s.name LIKE ? OR s.model LIKE ? OR s.endpoint LIKE ? OR s.trace_id LIKE ?)")
            like = f"%{q}%"
            params += [like, like, like, like]
        if since:
            where.append("s.started_at >= ?")
            params.append(float(since))
        clause = " AND ".join(where)
        conn = self._conn()
        total = conn.execute(f"SELECT COUNT(*) c FROM obs_spans s WHERE {clause}", params).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT s.id, s.trace_id, s.type, s.name, s.provider, s.model, s.endpoint,
                       s.status, s.status_code, s.started_at, s.latency_ms,
                       s.input_tokens, s.output_tokens, s.request_chars, s.response_chars,
                       s.truncated, s.error, t.question, t.session_id, t.kind AS trace_kind
                FROM obs_spans s LEFT JOIN obs_traces t ON t.id = s.trace_id
                WHERE {clause}
                ORDER BY s.started_at DESC LIMIT ? OFFSET ?""",
            params + [max(1, min(limit, 200)), max(0, offset)],
        ).fetchall()
        return {"total": total, "items": [dict(r) for r in rows]}

    def get_call(self, span_id: str) -> dict | None:
        row = self._conn().execute(
            """SELECT s.*, t.question, t.session_id, t.kind AS trace_kind
               FROM obs_spans s LEFT JOIN obs_traces t ON t.id = s.trace_id
               WHERE s.id = ?""",
            (span_id,),
        ).fetchone()
        return self._row(row, ("meta",))

    def traces_for_session(self, session_id: str, limit: int = 100) -> list[dict]:
        rows = self._conn().execute(
            """SELECT id, kind, status, question, started_at, latency_ms, rounds, tokens,
                      tokens_in, tokens_out, citations, external_calls, gate, error
               FROM obs_traces WHERE session_id = ?
               ORDER BY started_at DESC LIMIT ?""",
            (session_id, max(1, min(limit, 200))),
        ).fetchall()
        return [dict(r) for r in rows]

    def sessions_rollup(self, limit: int = 5000) -> dict[str, dict]:
        """按会话聚合观测指标，供「会话与问答记录」列表使用（一次查询，不做 N+1）。"""
        rows = self._conn().execute(
            """SELECT session_id,
                      COUNT(*) AS traces,
                      SUM(latency_ms) AS latency_ms,
                      SUM(tokens_in + tokens_out) AS tokens,
                      SUM(CASE WHEN status IN ('error','incomplete') THEN 1 ELSE 0 END) AS errors,
                      MAX(started_at) AS last_at,
                      (SELECT status FROM obs_traces t2
                        WHERE t2.session_id = t1.session_id
                        ORDER BY started_at DESC LIMIT 1) AS last_status
               FROM obs_traces t1
               WHERE session_id IS NOT NULL AND session_id != ''
               GROUP BY session_id
               ORDER BY last_at DESC LIMIT ?""",
            (max(1, int(limit)),),
        ).fetchall()
        return {
            r["session_id"]: {
                "traces": r["traces"],
                "latency_ms": int(r["latency_ms"] or 0),
                "tokens": int(r["tokens"] or 0),
                "errors": int(r["errors"] or 0),
                "last_at": r["last_at"],
                "last_status": r["last_status"] or "",
            }
            for r in rows
        }

    # ---------------- 聚合 ----------------

    def overview(self, window_hours: float = 24) -> dict:
        since = time.time() - float(window_hours) * 3600
        conn = self._conn()
        traces = [dict(r) for r in conn.execute(
            """SELECT status, kind, session_id, latency_ms, tokens, tokens_in, tokens_out,
                      external_calls, errors, gate
               FROM obs_traces WHERE started_at >= ?""",
            (since,),
        ).fetchall()]

        def _pct(values: list[int], p: float) -> int:
            if not values:
                return 0
            ordered = sorted(values)
            idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * p))))
            return int(ordered[idx])

        by_status: dict[str, int] = {}
        by_kind: dict[str, int] = {}
        gates: dict[str, int] = {}
        latencies = [t["latency_ms"] for t in traces if t["status"] not in {"running"}]
        for t in traces:
            by_status[t["status"]] = by_status.get(t["status"], 0) + 1
            by_kind[t["kind"]] = by_kind.get(t["kind"], 0) + 1
            if t["gate"]:
                gates[t["gate"]] = gates.get(t["gate"], 0) + 1

        finished = [t for t in traces if t["status"] not in {"running"}]
        passed = sum(1 for t in finished if t["status"] == "passed")
        failed = sum(1 for t in finished if t["status"] in {"error", "degraded", "give_up", "blocked"})

        spans = [dict(r) for r in conn.execute(
            """SELECT type, status, model, latency_ms, input_tokens, output_tokens
               FROM obs_spans WHERE started_at >= ?""",
            (since,),
        ).fetchall()]
        by_type: dict[str, dict] = {}
        by_model: dict[str, dict] = {}
        for s in spans:
            slot = by_type.setdefault(
                s["type"], {"type": s["type"], "calls": 0, "errors": 0, "latency_ms": 0, "tokens": 0}
            )
            slot["calls"] += 1
            slot["latency_ms"] += s["latency_ms"] or 0
            slot["tokens"] += (s["input_tokens"] or 0) + (s["output_tokens"] or 0)
            if s["status"] != "ok":
                slot["errors"] += 1
            if s["model"]:
                slot = by_model.setdefault(
                    s["model"], {"model": s["model"], "calls": 0, "latency_ms": 0, "tokens": 0}
                )
                slot["calls"] += 1
                slot["latency_ms"] += s["latency_ms"] or 0
                slot["tokens"] += (s["input_tokens"] or 0) + (s["output_tokens"] or 0)

        for slot in by_type.values():
            slot["avg_ms"] = int(slot["latency_ms"] / slot["calls"]) if slot["calls"] else 0
        for slot in by_model.values():
            slot["avg_ms"] = int(slot["latency_ms"] / slot["calls"]) if slot["calls"] else 0

        call_types = {"generation", "embedding", "rerank"}
        external_types = [s for s in by_type.values() if s["type"] in call_types]
        call_total = sum(s["calls"] for s in external_types)
        call_errors = sum(s["errors"] for s in external_types)

        return {
            "window_hours": window_hours,
            "traces": {
                "total": len(traces),
                "running": by_status.get("running", 0),
                "passed": passed,
                "failed": failed,
                "by_status": by_status,
                "by_kind": by_kind,
                "sessions": len({
                    t["session_id"] for t in traces
                    if t["session_id"] and t["kind"] == "chat"
                }),
            },
            "latency": {
                "avg": int(sum(latencies) / len(latencies)) if latencies else 0,
                "p50": _pct(latencies, 0.50),
                "p95": _pct(latencies, 0.95),
                "max": max(latencies) if latencies else 0,
            },
            "quality": {
                "pass_rate": round(passed / len(finished), 4) if finished else 0.0,
                "fail_rate": round(failed / len(finished), 4) if finished else 0.0,
                "gates": gates,
            },
            "tokens": {
                "in": sum(t["tokens_in"] or 0 for t in traces),
                "out": sum(t["tokens_out"] or 0 for t in traces),
                "estimated": sum(t["tokens"] or 0 for t in traces),
            },
            "external": {
                "total": call_total,
                "errors": call_errors,
                "error_rate": round(call_errors / call_total, 4) if call_total else 0.0,
                "by_type": sorted(external_types, key=lambda x: -x["calls"]),
                "by_model": sorted(by_model.values(), key=lambda x: -x["calls"])[:8],
            },
            "spans": {
                "total": len(spans),
                "by_type": sorted(by_type.values(), key=lambda x: -x["calls"]),
            },
            "recent": self.list_traces(since=since, limit=8)["items"],
        }

    def timeseries(self, window_hours: float = 24, buckets: int = 24) -> dict:
        buckets = max(4, min(int(buckets), 96))
        end = time.time()
        span = float(window_hours) * 3600
        step = span / buckets
        start = end - span
        rows = self._conn().execute(
            """SELECT started_at, status, latency_ms, tokens_in, tokens_out
               FROM obs_traces WHERE started_at >= ?""",
            (start,),
        ).fetchall()
        slots = [
            {"t": start + i * step, "traces": 0, "passed": 0, "failed": 0, "calls": 0,
             "latency_ms": 0, "tokens": 0}
            for i in range(buckets)
        ]
        for r in rows:
            idx = int((float(r["started_at"]) - start) / step)
            idx = min(buckets - 1, max(0, idx))
            slot = slots[idx]
            slot["traces"] += 1
            if r["status"] == "passed":
                slot["passed"] += 1
            elif r["status"] not in {"running"}:
                slot["failed"] += 1
            slot["latency_ms"] += r["latency_ms"] or 0
            slot["tokens"] += (r["tokens_in"] or 0) + (r["tokens_out"] or 0)

        out = []
        for slot in slots:
            n = slot["traces"]
            out.append({
                **slot,
                "avg_ms": int(slot["latency_ms"] / n) if n else 0,
                "label": time.strftime("%H:%M", time.localtime(slot["t"])),
            })
        return {"buckets": out, "step_s": int(step)}

    def stats(self) -> dict:
        conn = self._conn()
        counts = {
            name: conn.execute(f"SELECT COUNT(*) c FROM {name}").fetchone()["c"]
            for name in ("obs_meta", "obs_traces", "obs_spans", "obs_events")
        }
        size_kb = round(self.path.stat().st_size / 1024, 1) if self.path.exists() else 0
        return {
            "path": str(self.path),
            "size_kb": size_kb,
            "counts": counts,
            "schema_version": SCHEMA_VERSION,
            "max_body_chars": self.max_body_chars,
        }

    # ---------------- 维护 ----------------

    def prune(self, days: float = 30.0, vacuum: bool = False) -> dict:
        """按时间清理观测数据。业务会话不受影响（在另一个库里）。"""
        cutoff = time.time() - max(0.0, float(days)) * 86400
        removed = 0
        with self._conn() as conn:
            while True:
                ids = [r["id"] for r in conn.execute(
                    "SELECT id FROM obs_traces WHERE started_at < ? LIMIT 500", (cutoff,)
                ).fetchall()]
                if not ids:
                    break
                marks = ",".join("?" * len(ids))
                conn.execute(f"DELETE FROM obs_spans WHERE trace_id IN ({marks})", ids)
                conn.execute(f"DELETE FROM obs_events WHERE trace_id IN ({marks})", ids)
                conn.execute(f"DELETE FROM obs_traces WHERE id IN ({marks})", ids)
                removed += len(ids)
        if vacuum:
            self._conn().execute("VACUUM")
        return {"removed_traces": removed, "cutoff": cutoff}


# ---------------- 单例 ----------------

_store: ObsStore | None = None
_disabled = False
_lock = threading.Lock()


def _settings() -> tuple[bool, Path, int, bool]:
    from ..config import ROOT, load_config

    cfg = load_config()
    obs = cfg.observability
    path = Path(obs.db_path)
    if not path.is_absolute():
        path = ROOT / path
    return bool(obs.enabled), path, int(obs.max_body_chars), bool(obs.record_payload)


def get_store() -> ObsStore | None:
    """懒加载单例。禁用或初始化失败时返回 None，调用方一律走 no-op。"""
    global _store, _disabled
    if _store is not None:
        return _store
    with _lock:
        if _store is not None:
            return _store
        if _disabled:
            return None
        enabled, path, cap, record_payload = _settings()
        if not enabled:
            _disabled = True
            return None
        try:
            _store = ObsStore(path, max_body_chars=cap, record_payload=record_payload)
        except Exception:  # noqa: BLE001  观测不可用不得影响主链路
            _disabled = True
            return None
        return _store


def configure(path: str | Path, max_body_chars: int = 20000, record_payload: bool = True) -> ObsStore:
    """显式指定观测库（测试与脚本用）。同时解除禁用状态。"""
    global _store, _disabled
    with _lock:
        _store = ObsStore(path, max_body_chars=max_body_chars, record_payload=record_payload)
        _disabled = False
        return _store


def disable() -> None:
    global _store, _disabled
    with _lock:
        _store = None
        _disabled = True
