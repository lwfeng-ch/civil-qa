"""AuthStore：用户、管理员会话令牌、审计日志。

令牌只存 sha256 摘要，原文仅在 Set-Cookie 中出现一次。
密码用标准库 scrypt（n=16384, r=8, p=1，约 16 MiB），不引入 passlib/argon2。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from ..db.migrate import migrate
from .keystore import SCHEMA_V2 as KEYSTORE_SCHEMA

SCRYPT_N, SCRYPT_R, SCRYPT_P = 16384, 8, 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'admin',
    created_at REAL NOT NULL,
    last_login_at REAL,
    disabled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS admin_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    last_seen_at REAL,
    ip TEXT,
    user_agent TEXT
);
CREATE INDEX IF NOT EXISTS idx_admin_sessions_exp ON admin_sessions(expires_at);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    actor TEXT NOT NULL,
    role TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    before TEXT,
    after TEXT,
    ip TEXT,
    result TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action, ts DESC);
CREATE TABLE IF NOT EXISTS usage_daily (
    owner_id TEXT NOT NULL,
    day TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (owner_id, day)
);
"""

# v1 是可重复执行的建表脚本：已有数据的老库执行它是 no-op。
# 新增结构改动时在末尾追加 (2, ...)、（3, ...），不要修改 v1。
#
# v2（2026-11-15）：per-user 模型密钥表。为什么单独一张表而不是塞进 users：
#   一个用户可能为多个 provider 各配一份 key，且将来要支持多模型并存。
#   表结构与加密设计见 app/auth/keystore.py 的模块注释。
MIGRATIONS: list = [(1, SCHEMA), (2, KEYSTORE_SCHEMA)]


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, n, r, p, salt_b64, hash_b64 = encoded.split("$")
        if algo != "scrypt":
            return False
        expected = _unb64(hash_b64)
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._conn()) as conn:
            migrate(conn, "auth", MIGRATIONS, backup_dir=self.path.parent / "backups")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    # ---------- users ----------

    def count_users(self) -> int:
        with closing(self._conn()) as conn:
            return int(conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"])

    def create_user(self, username: str, password: str, role: str = "admin") -> int:
        with closing(self._conn()) as conn:
            cur = conn.execute(
                "INSERT INTO users(username, password_hash, role, created_at) VALUES (?,?,?,?)",
                (username, hash_password(password), role, time.time()),
            )
            conn.commit()
            return int(cur.lastrowid)

    def ensure_bootstrap(self, username: str, password: str) -> None:
        with closing(self._conn()) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO users(username, password_hash, role, created_at) VALUES (?,?,?,?)",
                (username, hash_password(password), "admin", time.time()),
            )
            conn.commit()

    def get_by_username(self, username: str) -> sqlite3.Row | None:
        with closing(self._conn()) as conn:
            return conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()

    def set_disabled(self, user_id: int, disabled: bool) -> None:
        with closing(self._conn()) as conn:
            conn.execute("UPDATE users SET disabled=? WHERE id=?", (1 if disabled else 0, user_id))
            conn.commit()

    def verify_login(self, username: str, password: str) -> dict | None:
        row = self.get_by_username(username)
        if row is None or row["disabled"]:
            return None
        if not verify_password(password, row["password_hash"]):
            return None
        with closing(self._conn()) as conn:
            conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (time.time(), row["id"]))
            conn.commit()
        return {"id": int(row["id"]), "username": row["username"], "role": row["role"]}

    # ---------- sessions ----------

    def create_session(
        self, user_id: int, ttl_s: int = 28800, ip: str = "", user_agent: str = ""
    ) -> tuple[str, float]:
        token = secrets.token_urlsafe(32)
        now = time.time()
        expires = now + ttl_s
        with closing(self._conn()) as conn:
            conn.execute(
                "INSERT INTO admin_sessions(token_hash, user_id, created_at, expires_at, last_seen_at, ip, user_agent)"
                " VALUES (?,?,?,?,?,?,?)",
                (_hash_token(token), user_id, now, expires, now, ip, user_agent[:200]),
            )
            conn.commit()
        return token, expires

    def resolve_session(self, token: str) -> dict | None:
        if not token:
            return None
        now = time.time()
        with closing(self._conn()) as conn:
            row = conn.execute(
                """SELECT u.id, u.username, u.role, u.disabled, s.expires_at
                   FROM admin_sessions s JOIN users u ON u.id = s.user_id
                   WHERE s.token_hash=? AND s.expires_at > ?""",
                (_hash_token(token), now),
            ).fetchone()
            if row is None or row["disabled"]:
                return None
            conn.execute(
                "UPDATE admin_sessions SET last_seen_at=? WHERE token_hash=?",
                (now, _hash_token(token)),
            )
            conn.commit()
        return {"id": int(row["id"]), "username": row["username"], "role": row["role"]}

    def revoke_session(self, token: str) -> None:
        with closing(self._conn()) as conn:
            conn.execute("DELETE FROM admin_sessions WHERE token_hash=?", (_hash_token(token),))
            conn.commit()

    # ---------- owner 迁移 ----------

    def migrate_owner(self, old_owner: str, new_owner: str) -> int:
        """身份库里没有按 owner 归属的业务数据，迁移恒为空（返回 0）。

        保留这个同名接口，是为了让调用方不必分库判断即可统一做一次迁移；
        真正的会话归属迁移在 ChatStore。审计记录不随会话归属变更而改写。
        """
        return 0

    # ---------- audit ----------

    def audit(
        self,
        action: str,
        *,
        actor: str = "anon",
        role: str = "anon",
        target: str = "",
        before: str = "",
        after: str = "",
        ip: str = "",
        result: str = "ok",
    ) -> None:
        try:
            with closing(self._conn()) as conn:
                conn.execute(
                    "INSERT INTO audit_log(ts, actor, role, action, target, before, after, ip, result)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (time.time(), actor, role, action, target, before, after, ip, result),
                )
                conn.commit()
        except sqlite3.Error:
            # 审计失败不得影响主请求
            pass

    def recent_audit(self, limit: int = 50) -> list[dict]:
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT * FROM audit_log ORDER BY ts DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- usage ----------

    def bump_usage(
        self, owner_id: str, requests: int = 0, tokens: int = 0, day: str | None = None
    ) -> None:
        """累加当日用量。upsert 而非 read-modify-write，并发下不会丢计数。"""
        from ..guard.quota import today

        day = day or today()
        now = time.time()
        with closing(self._conn()) as conn:
            conn.execute(
                """INSERT INTO usage_daily(owner_id, day, requests, tokens, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(owner_id, day) DO UPDATE SET
                     requests = requests + excluded.requests,
                     tokens = tokens + excluded.tokens,
                     updated_at = excluded.updated_at""",
                (owner_id, day, int(requests), int(tokens), now),
            )
            conn.commit()

    def usage_on(self, owner_id: str, day: str | None = None) -> dict:
        from ..guard.quota import today

        day = day or today()
        with closing(self._conn()) as conn:
            row = conn.execute(
                "SELECT requests, tokens FROM usage_daily WHERE owner_id=? AND day=?",
                (owner_id, day),
            ).fetchone()
        return {"requests": int(row["requests"]), "tokens": int(row["tokens"])} if row else {
            "requests": 0,
            "tokens": 0,
        }

    def usage_today_all(self, day: str | None = None) -> dict:
        """全站当日用量汇总：管理员看板用，owner_id 固定为 `*` 以便与单主体区分。"""
        from ..guard.quota import today

        day = day or today()
        with closing(self._conn()) as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(requests),0) r, COALESCE(SUM(tokens),0) t FROM usage_daily WHERE day=?",
                (day,),
            ).fetchone()
        return {"owner_id": "*", "day": day, "requests": int(row["r"]), "tokens": int(row["t"])}

    def reset_usage(self, owner_id: str | None = None) -> None:
        """清空用量计数：测试隔离用，运维手动解封也走这里。"""
        with closing(self._conn()) as conn:
            if owner_id:
                conn.execute("DELETE FROM usage_daily WHERE owner_id=?", (owner_id,))
            else:
                conn.execute("DELETE FROM usage_daily")
            conn.commit()
