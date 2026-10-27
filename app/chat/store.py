"""会话存储：支持前端多轮问答。

只存问答文本、引用与会话属主标识，不存任何用户身份信息。
历史投影只取最近 N 轮，避免上下文无限膨胀（也是开题里「多轮指代」的实现基础）。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path

from ..db.migrate import migrate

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
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    owner_id TEXT NOT NULL,
    rating INTEGER NOT NULL,
    reason TEXT,
    comment TEXT,
    created_at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    reviewed_by TEXT,
    reviewed_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_fb_unique ON feedback(message_id, owner_id);
CREATE INDEX IF NOT EXISTS idx_fb_status ON feedback(status, created_at DESC);
"""


def _add_owner_id(conn: sqlite3.Connection) -> None:
    """v2：给会话补属主列。

    老库可能已被旧实现手工加过这一列，所以必须先查 table_info；
    索引必须建在列之后，否则对没有该列的老库直接报 no such column
    ——这是把建表与建索引写在同一段脚本里踩过的坑。
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
    if "owner_id" not in cols:
        conn.execute("ALTER TABLE sessions ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sessions_owner ON sessions(owner_id, updated_at DESC)"
    )


# v1 必须是可重复执行的 IF NOT EXISTS 脚本：「有数据但没有版本号」的老库
# 跑 v1 是 no-op，所有增量落在 v2 及以后。
MIGRATIONS: list = [(1, SCHEMA), (2, _add_owner_id)]


class ChatStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._conn()
        try:
            migrate(conn, "sessions", MIGRATIONS, backup_dir=self.path.parent / "backups")
        finally:
            conn.close()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def create(self, title: str = "", owner_id: str = "") -> str:
        sid = uuid.uuid4().hex[:12]
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO sessions(id, title, owner_id, created_at, updated_at) VALUES (?,?,?,?,?)",
                (sid, title[:60], owner_id, now, now),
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
    ) -> int:
        now = time.time()
        with self._conn() as conn:
            cur = conn.execute(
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
            return int(cur.lastrowid)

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
                "SELECT id, role, content, citations, meta, created_at FROM messages WHERE session_id=? ORDER BY id",
                (sid,),
            ).fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "message_id": r["id"],
                    "role": r["role"],
                    "content": r["content"],
                    "citations": json.loads(r["citations"] or "[]"),
                    "meta": json.loads(r["meta"] or "{}"),
                    "created_at": r["created_at"],
                }
            )
        return out

    def delete(self, sid: str) -> bool:
        """删会话及其全部消息。消息先删，避免残留孤儿行。"""
        with self._conn() as conn:
            conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
            cur = conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
            conn.commit()
        return int(cur.rowcount) > 0

    def owns(self, sid: str, owner_id: str) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT owner_id FROM sessions WHERE id=?", (sid,)).fetchone()
        if row is None:
            return False
        stored = row["owner_id"]
        if stored == owner_id:
            return True
        # 迁移前的历史会话（owner_id='') 只允许管理员读取
        return stored == "" and owner_id.startswith("u:")

    def migrate_owner(self, old_owner: str, new_owner: str) -> int:
        """把匿名（或旧身份）名下的会话整体转给新属主；只匹配传入的旧值。"""
        if not old_owner or old_owner == new_owner:
            return 0
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE sessions SET owner_id=? WHERE owner_id=?", (new_owner, old_owner)
            )
            conn.commit()
            return int(cur.rowcount)

    def recent(self, limit: int = 30, owner_id: str | None = None) -> list[dict]:
        sql = """SELECT s.id, s.title, s.owner_id, s.updated_at,
                        (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS n
                 FROM sessions s"""
        params: list = []
        if owner_id is not None:
            sql += " WHERE s.owner_id=?"
            params.append(owner_id)
        sql += " ORDER BY s.updated_at DESC LIMIT ?"
        params.append(limit)
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    # ---------------- 反馈闭环 ----------------

    def message_belongs(self, message_id: int, session_id: str) -> dict | None:
        """确认消息存在且属于指定会话，返回该行（供校验 role）。"""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id, role, content FROM messages WHERE id=? AND session_id=?",
                (message_id, session_id),
            ).fetchone()
        return dict(row) if row else None

    def add_feedback(
        self,
        *,
        session_id: str,
        message_id: int,
        owner_id: str,
        rating: int,
        reason: str = "",
        comment: str = "",
    ) -> int:
        """同一消息同一主体的反馈做 upsert，返回真实 id。"""
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO feedback(session_id, message_id, owner_id, rating, reason, comment, created_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(message_id, owner_id) DO UPDATE SET
                     rating=excluded.rating, reason=excluded.reason,
                     comment=excluded.comment, created_at=excluded.created_at""",
                (session_id, message_id, owner_id, int(rating), reason[:40], comment[:500], now),
            )
            row = conn.execute(
                "SELECT id FROM feedback WHERE message_id=? AND owner_id=?", (message_id, owner_id)
            ).fetchone()
            conn.commit()
            return int(row["id"])

    def list_feedback(self, status: str = "open", limit: int = 50) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM feedback WHERE status=? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def review_feedback(self, fid: int, status: str, reviewer: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE feedback SET status=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                (status, reviewer, time.time(), fid),
            )
            conn.commit()
            return int(cur.rowcount) > 0

    def feedback_export(self, limit: int = 500) -> list[dict]:
        """导出已采纳反馈对应的问答对，作为评测集候选。

        「上一条 user 消息」子查询必须带 session_id 约束：messages.id 全局自增，
        但上一条 user 消息永远在同一会话内，跨会话串号会被该条件挡掉。
        """
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT f.id, f.session_id, f.message_id, f.rating, f.reason, f.comment,
                          f.status, f.created_at, a.content AS answer,
                          (SELECT content FROM messages u
                            WHERE u.session_id=f.session_id AND u.id<f.message_id AND u.role='user'
                            ORDER BY u.id DESC LIMIT 1) AS question
                   FROM feedback f LEFT JOIN messages a ON a.id=f.message_id
                   WHERE f.status='accepted'
                   ORDER BY f.created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
