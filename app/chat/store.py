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
from ..security.pii import mask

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
_FEEDBACK_REVISIONS = """
ALTER TABLE feedback ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;
ALTER TABLE feedback ADD COLUMN review_note TEXT NOT NULL DEFAULT '';
CREATE TABLE feedback_history (
    feedback_id INTEGER NOT NULL, revision INTEGER NOT NULL, rating INTEGER NOT NULL,
    reason TEXT, comment TEXT, created_at REAL NOT NULL, status TEXT NOT NULL,
    reviewed_by TEXT, reviewed_at REAL, review_note TEXT NOT NULL,
    PRIMARY KEY (feedback_id, revision)
);
CREATE INDEX feedback_session ON feedback(session_id);
CREATE TABLE feedback_sets (
    feedback_id INTEGER NOT NULL, revision INTEGER NOT NULL, creator_id INTEGER NOT NULL,
    set_id TEXT NOT NULL, version TEXT NOT NULL,
    PRIMARY KEY (feedback_id, revision, creator_id)
);
"""
MIGRATIONS: list = [(1, SCHEMA), (2, _add_owner_id), (3, _FEEDBACK_REVISIONS)]


def _redact(record):
    for key in ("question", "answer", "reason", "comment", "review_note"):
        if record.get(key):
            record[key] = mask(record[key])[0]
    return record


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
            mid = self._append(conn, sid, role, content, citations, meta, now)
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
            return mid

    @staticmethod
    def _append(conn, sid, role, content, citations, meta, now):
        cur = conn.execute(
            "INSERT INTO messages(session_id, role, content, citations, meta, created_at) VALUES (?,?,?,?,?,?)",
            (sid, role, content, json.dumps(citations or [], ensure_ascii=False),
             json.dumps(meta or {}, ensure_ascii=False), now),
        )
        return int(cur.lastrowid)

    def append_pair(self, sid: str, question: str, answer: str, citations=None, meta=None) -> int:
        """异步答复与原问题原子入库，提交时再次检查会话是否已删除。"""
        now = time.time()
        with self._conn() as conn:
            if not conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid)).rowcount:
                raise LookupError("会话已删除")
            mid = self._append(conn, sid, "user", question, [], {}, now)
            tags = {**(meta or {}), "user_message_id": mid}
            return self._append(conn, sid, "assistant", answer, citations, tags, now)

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
                """SELECT m.id, m.role, m.content, m.citations, m.meta, m.created_at,
                          f.rating, f.reason, f.status AS review_status, f.review_note, f.revision, f.reviewed_at
                   FROM messages m JOIN sessions s ON s.id=m.session_id
                   LEFT JOIN feedback f ON f.session_id=s.id AND f.message_id=m.id AND f.owner_id=s.owner_id
                   WHERE m.session_id=? ORDER BY m.id""",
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
            if r["rating"] is not None:
                out[-1]["feedback"] = _redact({k: r[k] for k in
                    ("rating", "reason", "review_status", "review_note", "revision", "reviewed_at")})
        return out

    def delete(self, sid: str) -> bool:
        """删会话及其全部消息。消息先删，避免残留孤儿行。"""
        with self._conn() as conn:
            for table in ("feedback_sets", "feedback_history"):
                conn.execute(f"DELETE FROM {table} WHERE feedback_id IN (SELECT id FROM feedback WHERE session_id=?)",
                             (sid,))
            conn.execute("DELETE FROM feedback WHERE session_id=?", (sid,))
            conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
            cur = conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
            conn.commit()
        return int(cur.rowcount) > 0

    def owns(self, sid: str, owner_id: str, *, personal_only: bool = False) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT owner_id FROM sessions WHERE id=?", (sid,)).fetchone()
        if row is None:
            return False
        stored = row["owner_id"]
        if stored == owner_id:
            return True
        # 兼容旧数据迁移工具。所有个人端 API 必须严格匹配，旧无主会话仅能经授权监控查询。
        return not personal_only and stored == "" and owner_id.startswith("u:")

    def migrate_owner(self, old_owner: str, new_owner: str) -> int:
        """把匿名（或旧身份）名下的会话整体转给新属主；只匹配传入的旧值。"""
        if not old_owner or old_owner == new_owner:
            return 0
        with self._conn() as conn:
            conn.execute(
                """UPDATE feedback SET owner_id=? WHERE owner_id=?
                   AND session_id IN (SELECT id FROM sessions WHERE owner_id=?)""",
                (new_owner, old_owner, old_owner),
            )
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
        """相同反馈幂等，实质改评保留上版并重开待审。"""
        now = time.time()
        reason = mask(reason)[0][:40]
        comment = mask(comment)[0][:500]
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            original = conn.execute(
                """SELECT 1 FROM messages m JOIN sessions s ON s.id=m.session_id
                   WHERE m.id=? AND m.session_id=? AND m.role='assistant' AND s.owner_id=?""",
                (message_id, session_id, owner_id),
            ).fetchone()
            if not original:
                raise LookupError("消息不存在")
            old = conn.execute(
                "SELECT * FROM feedback WHERE message_id=? AND owner_id=?", (message_id, owner_id)
            ).fetchone()
            if old:
                if (old["rating"], old["reason"] or "", old["comment"] or "") == (rating, reason, comment):
                    return int(old["id"])
                conn.execute(
                    """INSERT INTO feedback_history
                       SELECT id,revision,rating,reason,comment,created_at,status,reviewed_by,reviewed_at,review_note
                       FROM feedback WHERE id=?""", (old["id"],)
                )
            conn.execute(
                """INSERT INTO feedback(session_id, message_id, owner_id, rating, reason, comment, created_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(message_id, owner_id) DO UPDATE SET
                     rating=excluded.rating, reason=excluded.reason,
                     comment=excluded.comment, created_at=excluded.created_at, revision=feedback.revision+1,
                     status='open',reviewed_by=NULL,reviewed_at=NULL,review_note=''""",
                (session_id, message_id, owner_id, int(rating), reason, comment, now),
            )
            row = conn.execute(
                "SELECT id FROM feedback WHERE message_id=? AND owner_id=?", (message_id, owner_id)
            ).fetchone()
            conn.commit()
            return int(row["id"])

    def feedback_page(self, status="open", limit=50, offset=0, fid=None, creator=None):
        """只展示仍有原答复的记录。登录主体标识和会话 Cookie 不进入管理列表。"""
        where = ["1=1"]
        params = []
        if status != "all":
            where.append("f.status=?")
            params.append(status)
        if fid is not None:
            where.append("f.id=?")
            params.append(fid)
        source = """FROM feedback f
                    JOIN messages m ON m.id=f.message_id AND m.session_id=f.session_id AND m.role='assistant'
                    JOIN sessions s ON s.id=f.session_id
                    WHERE """ + " AND ".join(where)
        rows = []
        with self._conn() as c:
            c.execute("BEGIN")
            total = c.execute("SELECT COUNT(*) " + source, params).fetchone()[0]
            for entry in c.execute(
                """SELECT f.id,f.session_id,f.message_id,f.rating,f.reason,f.comment,f.created_at,
                   f.status,f.reviewed_at,f.revision,f.review_note,m.content AS answer,m.citations,m.meta """ +
                source + " ORDER BY f.created_at DESC,f.id DESC LIMIT ? OFFSET ?", (*params, limit, offset)
            ):
                row = dict(entry)
                meta = json.loads(row.pop("meta") or "{}")
                row["answer_status"] = meta.get("status")
                row["trace_id"] = meta.get("trace_id") or None
                row["citations"] = json.loads(row["citations"] or "[]")
                user_id = meta.get("user_message_id")
                # 旧消息没有明确指针，只允许回看同一会话、且在这份答复之前的提问。
                source_question = c.execute(
                    """SELECT id,content FROM messages WHERE session_id=? AND role='user' AND id<?
                       AND (? IS NULL OR id=?) ORDER BY id DESC LIMIT 1""",
                    (row["session_id"], row["message_id"], user_id, user_id),
                ).fetchone()
                row["question"] = source_question["content"] if source_question else ""
                row["context"] = []
                if source_question and limit <= 200:
                    previous = c.execute(
                        "SELECT role,content FROM messages WHERE session_id=? AND id<? ORDER BY id DESC LIMIT 4",
                        (row["session_id"], source_question["id"]),
                    ).fetchall()
                    row["context"] = [dict(role=r["role"], content=mask(r["content"])[0][:1200])
                                      for r in reversed(previous)]
                row["history"] = [_redact(dict(r)) for r in c.execute(
                    """SELECT revision,rating,reason,status,review_note,reviewed_at,created_at
                       FROM feedback_history WHERE feedback_id=? ORDER BY revision DESC LIMIT 20""", (row["id"],))]
                row["regression"] = None
                if creator is not None:
                    link = c.execute(
                        "SELECT set_id,version FROM feedback_sets WHERE feedback_id=? AND revision=? AND creator_id=?",
                        (row["id"], row["revision"], creator),
                    ).fetchone()
                    row["regression"] = dict(link) if link else None
                rows.append(_redact(row))
        return dict(items=rows, total=total)

    def list_feedback(self, status: str = "open", limit: int = 50) -> list[dict]:
        return self.feedback_page(status, limit)["items"]

    def review_feedback(self, fid: int, status: str, reviewer: str, *, revision=None, review_note="") -> bool:
        if status not in ("accepted", "rejected"):
            raise ValueError("审核状态不正确")
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT status,revision FROM feedback WHERE id=?", (fid,)).fetchone()
            if not old:
                return False
            if revision is None and old["revision"] > 1 and conn.execute(
                "SELECT 1 FROM feedback_history WHERE feedback_id=? AND status!='open' LIMIT 1", (fid,)
            ).fetchone():
                raise ValueError("反馈已在审阅后修改，请刷新并确认新版本")
            if old["status"] != "open" or (revision is not None and revision != old["revision"]):
                raise ValueError("反馈已更新或已处理，请刷新后查看")
            conn.execute(
                "UPDATE feedback SET status=?, reviewed_by=?, reviewed_at=?, review_note=? WHERE id=?",
                (status, reviewer, time.time(), mask(review_note.strip())[0][:300], fid),
            )
            return True

    def feedback_export(self, limit: int = 500) -> list[dict]:
        """导出已采纳反馈对应的问答对，作为评测集候选。

        「上一条 user 消息」子查询必须带 session_id 约束：messages.id 全局自增，
        但上一条 user 消息永远在同一会话内，跨会话串号会被该条件挡掉。
        """
        # 仅投影已采纳版本，不为批量导出加载上下文、引文和历次审核记录。
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT f.id, f.session_id, f.message_id, f.rating, f.reason, f.comment,
                          f.status, f.created_at, f.revision, a.content AS answer,
                          (SELECT content FROM messages u
                           WHERE u.session_id=f.session_id AND u.id<f.message_id AND u.role='user'
                             AND (json_extract(a.meta,'$.user_message_id') IS NULL
                                  OR u.id=json_extract(a.meta,'$.user_message_id'))
                           ORDER BY u.id DESC LIMIT 1) AS question
                   FROM feedback f JOIN messages a ON a.id=f.message_id AND a.session_id=f.session_id
                   JOIN sessions s ON s.id=f.session_id
                   WHERE f.status='accepted' AND a.role='assistant'
                   ORDER BY f.created_at DESC, f.id DESC LIMIT ?""",
                (limit,),
            )
            return [_redact(dict(row)) for row in rows]
