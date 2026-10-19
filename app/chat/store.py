"""会话存储：支持前端多轮问答。

只存问答文本与引用，不存任何用户身份信息。
历史投影只取最近 N 轮，避免上下文无限膨胀（也是开题里「多轮指代」的实现基础）。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    title      TEXT,
    created_at REAL,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    citations  TEXT,
    meta       TEXT,
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id, id);
"""


class ChatStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def create(self, title: str = "") -> str:
        sid = uuid.uuid4().hex[:12]
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?,?,?,?)",
                (sid, title[:60], now, now),
            )
        return sid

    def exists(self, sid: str) -> bool:
        with self._conn() as conn:
            return conn.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone() is not None

    def append(
        self,
        sid: str,
        role: str,
        content: str,
        citations: list | None = None,
        meta: dict | None = None,
    ) -> None:
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO messages(session_id, role, content, citations, meta, created_at) VALUES (?,?,?,?,?,?)",
                (
                    sid,
                    role,
                    content,
                    json.dumps(citations or [], ensure_ascii=False),
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                ),
            )
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))

    def history(self, sid: str, max_turns: int = 5) -> list[dict]:
        """取最近 N 轮，裁剪为 model 可直接消费的 role/content。"""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT role, content FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (sid, max_turns * 2),
            ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def messages(self, sid: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT role, content, citations, meta, created_at FROM messages WHERE session_id=? ORDER BY id",
                (sid,),
            ).fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "role": r["role"],
                    "content": r["content"],
                    "citations": json.loads(r["citations"] or "[]"),
                    "meta": json.loads(r["meta"] or "{}"),
                    "created_at": r["created_at"],
                }
            )
        return out

    def recent(self, limit: int = 30) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT s.id, s.title, s.updated_at,
                          (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS n
                   FROM sessions s ORDER BY s.updated_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
