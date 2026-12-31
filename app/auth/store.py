"""AuthStore：用户、管理员会话令牌、审计日志。

令牌只存 sha256 摘要，原文仅在 Set-Cookie 中出现一次。
密码用标准库 scrypt（n=16384, r=8, p=1，约 16 MiB），不引入 passlib/argon2。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from ..db.migrate import migrate
from . import rbac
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
SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS roles (
    name        TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    builtin     INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS permissions (
    name        TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    group_name  TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS role_permissions (
    role       TEXT NOT NULL,
    permission TEXT NOT NULL,
    PRIMARY KEY (role, permission)
);
CREATE INDEX IF NOT EXISTS idx_role_permissions_role ON role_permissions(role);
"""


def _add_user_profile_columns(conn: sqlite3.Connection) -> None:
    """v3 增量列：users 的显示名/更新时间/最后登录 IP，admin_sessions 的撤销时间。

    必须逐列 `PRAGMA table_info` 判存在再 ALTER：老库可能已被手工加过其中一列，
    重复 ALTER 会抛 duplicate column name，使整个迁移回滚（连带 v3 的三张表也没建成）。
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    for name, decl in (
        ("display_name", "TEXT NOT NULL DEFAULT ''"),
        ("updated_at", "REAL"),
        ("last_ip", "TEXT NOT NULL DEFAULT ''"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {name} {decl}")

    scols = {r["name"] for r in conn.execute("PRAGMA table_info(admin_sessions)").fetchall()}
    if "revoked_at" not in scols:
        conn.execute("ALTER TABLE admin_sessions ADD COLUMN revoked_at REAL")


# v1 是可重复执行的建表脚本：已有数据的老库执行它是 no-op。
MIGRATIONS: list = [
    (1, SCHEMA),
    (2, KEYSTORE_SCHEMA),
    (3, SCHEMA_V3),
    (4, _add_user_profile_columns),
]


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


def public_owner_id(owner: str) -> str:
    """匿名标识本身就是 Cookie 凭据，不能作为可展示的身份。"""
    return "anon" if owner.startswith("a_") else owner


def _audit_after(action: str, after: str | None) -> str | None:
    # 旧的查询留痕也可能在筛选条件中记录匿名身份。
    if action == "audit.query" and after:
        return re.sub(r"(?<!\w)a_\S*", "anon", after)
    return after


def _audit_row(row: sqlite3.Row) -> dict:
    return dict(row, actor=public_owner_id(row["actor"]), after=_audit_after(row["action"], row["after"]))


def session_key(token: str) -> str:
    """会话的**对外标识**：token 摘要前 16 位。

    前端要能列举/撤销会话，但绝不能拿到 token 原文（Cookie 是 HttpOnly，本来也读不到）。
    用摘要前缀而不是 `token_hash` 全值：全值本身就能直接当令牌去撞库（服务端比对的就是它），
    前缀不可反推、也不能用于认证，泄漏面为零。
    """
    return _hash_token(token)[:16]


class AuthStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._conn()) as conn:
            migrate(conn, "auth", MIGRATIONS, backup_dir=self.path.parent / "backups")
            self._seed_rbac(conn)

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

    def _seed_rbac(self, conn: sqlite3.Connection) -> None:
        """把代码里的权限点与内置角色落到库里。

        **幂等且不覆盖人工修改**，这是本函数唯一容易写错的地方：
          - permissions：按主键 upsert 展示字段（权限点目录会演进，需要刷新）；
          - roles：**只插入，不更新**。管理员改过的 label/description 必须保留——
            `INSERT OR IGNORE` 而不是 `ON CONFLICT DO UPDATE`。曾经的实现会覆盖，
            表现为「改完展示名、重启后又变回去」，属于配置不生效。
          - role_permissions：**仅当该角色的授权行为空时**才写入内置默认，
            且**超级角色完全不写**（它的权限是读取侧不变量，写进去只会成为陈旧副本）。
        """
        now = time.time()
        for name, label, group, desc in rbac.PERMISSION_CATALOG:
            conn.execute(
                """INSERT INTO permissions(name, label, group_name, description) VALUES (?,?,?,?)
                   ON CONFLICT(name) DO UPDATE SET
                     label=excluded.label, group_name=excluded.group_name,
                     description=excluded.description""",
                (name, label, group, desc),
            )
        for name, spec in rbac.BUILTIN_ROLES.items():
            conn.execute(
                "INSERT OR IGNORE INTO roles(name, label, description, builtin, created_at)"
                " VALUES (?,?,?,?,?)",
                (name, spec["label"], spec["description"], 1, now),
            )
            # 权限恒为全部的角色不需要落授权行；写了反而会与目录脱节。
            if name == rbac.SUPERUSER_ROLE:
                continue
            have = conn.execute(
                "SELECT COUNT(*) c FROM role_permissions WHERE role=?", (name,)
            ).fetchone()["c"]
            if have:
                continue
            for perm in rbac.expand(spec["permissions"]):
                conn.execute(
                    "INSERT OR IGNORE INTO role_permissions(role, permission) VALUES (?,?)",
                    (name, perm),
                )
        conn.commit()

    def create_user(
        self, username: str, password: str, role: str = "admin", display_name: str = ""
    ) -> int:
        now = time.time()
        with closing(self._conn()) as conn:
            cur = conn.execute(
                "INSERT INTO users(username, password_hash, role, created_at, display_name, updated_at)"
                " VALUES (?,?,?,?,?,?)",
                (username, hash_password(password), role, now, display_name, now),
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

    def get_user(self, user_id: int) -> dict | None:
        with closing(self._conn()) as conn:
            row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return dict(row) if row else None

    def set_disabled(self, user_id: int, disabled: bool) -> None:
        with closing(self._conn()) as conn:
            conn.execute(
                "UPDATE users SET disabled=?, updated_at=? WHERE id=?",
                (1 if disabled else 0, time.time(), user_id),
            )
            conn.commit()

    def update_user(self, user_id: int, **fields: object) -> bool:
        """按允许字段更新用户。白名单写在这里，而不是让调用方拼 SQL。"""
        allowed = {"role", "disabled", "display_name", "last_ip"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return False
        sets["updated_at"] = time.time()
        clause = ", ".join(f"{k}=?" for k in sets)
        with closing(self._conn()) as conn:
            cur = conn.execute(
                f"UPDATE users SET {clause} WHERE id=?", (*sets.values(), user_id)
            )
            conn.commit()
            return int(cur.rowcount) > 0

    def set_password(self, user_id: int, password: str) -> bool:
        with closing(self._conn()) as conn:
            cur = conn.execute(
                "UPDATE users SET password_hash=?, updated_at=? WHERE id=?",
                (hash_password(password), time.time(), user_id),
            )
            conn.commit()
            return int(cur.rowcount) > 0

    def count_active_admins(self) -> int:
        """启用中的管理员数量。用于拦「把最后一个管理员降级/禁用」这种自锁操作。"""
        with closing(self._conn()) as conn:
            return int(
                conn.execute(
                    "SELECT COUNT(*) c FROM users WHERE role='admin' AND disabled=0"
                ).fetchone()["c"]
            )

    def list_users(
        self,
        q: str = "",
        role: str = "",
        disabled: bool | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict], int]:
        where, params = ["1=1"], []
        if q.strip():
            where.append("(username LIKE ? OR display_name LIKE ?)")
            like = f"%{q.strip()}%"
            params += [like, like]
        if role:
            where.append("role=?")
            params.append(role)
        if disabled is not None:
            where.append("disabled=?")
            params.append(1 if disabled else 0)
        clause = " AND ".join(where)
        with closing(self._conn()) as conn:
            total = int(
                conn.execute(f"SELECT COUNT(*) c FROM users WHERE {clause}", params).fetchone()["c"]
            )
            rows = conn.execute(
                f"""SELECT id, username, display_name, role, disabled, created_at,
                           last_login_at, updated_at
                    FROM users WHERE {clause}
                    ORDER BY id LIMIT ? OFFSET ?""",
                params + [size, max(0, (page - 1) * size)],
            ).fetchall()
        return [dict(r) for r in rows], total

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
        self,
        user_id: int,
        ttl_s: int = 28800,
        ip: str = "",
        user_agent: str = "",
        max_sessions: int = 0,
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
            if max_sessions > 0:
                # 超出并发上限时踢掉**最旧**的活动会话。
                # 只在 active（未撤销、未过期）集合里数，否则一个用户只要历史会话够多
                # 就会在每次登录时把自己刚建的会话也一起清掉。
                conn.execute(
                    """UPDATE admin_sessions SET revoked_at=?
                       WHERE user_id=? AND revoked_at IS NULL AND expires_at>?
                         AND token_hash NOT IN (
                           SELECT token_hash FROM admin_sessions
                           WHERE user_id=? AND revoked_at IS NULL AND expires_at>?
                           ORDER BY created_at DESC LIMIT ?)""",
                    (now, user_id, now, user_id, now, max_sessions),
                )
            conn.commit()
        return token, expires

    def resolve_session(self, token: str) -> dict | None:
        if not token:
            return None
        now = time.time()
        with closing(self._conn()) as conn:
            row = conn.execute(
                """SELECT u.id, u.username, u.role, u.disabled, s.expires_at, s.last_seen_at,
                          s.created_at, s.revoked_at
                   FROM admin_sessions s JOIN users u ON u.id = s.user_id
                   WHERE s.token_hash=? AND s.expires_at > ?""",
                (_hash_token(token), now),
            ).fetchone()
            if row is None or row["disabled"] or row["revoked_at"] is not None:
                return None
            conn.execute(
                "UPDATE admin_sessions SET last_seen_at=? WHERE token_hash=?",
                (now, _hash_token(token)),
            )
            conn.commit()
        return {
            "id": int(row["id"]),
            "username": row["username"],
            "role": row["role"],
            "session_key": _hash_token(token)[:16],
            "expires_at": float(row["expires_at"]),
        }

    def resolve_session_with_idle(self, token: str, idle_timeout_s: int = 0) -> dict | None:
        """在 `resolve_session` 之上加闲置超时判定。

        单独一个方法而不是给 `resolve_session` 加参数，是为了让既有语义（只判绝对
        过期）保持完全不变——`tests/test_auth_store.py` 直接测它，而闲置超时默认 0（关）。

        注意：`resolve_session` 会把 `last_seen_at` 刷成 now，所以**必须先读旧值**
        再调用它。先 resolve 后查会永远读到 now，闲置超时形同虚设——这类「读了刚被
        自己覆盖的值」的错在本仓库已出现过一次（配额看板），故在此显式说明。
        """
        if idle_timeout_s <= 0:
            return self.resolve_session(token)
        if not token:
            return None
        with closing(self._conn()) as conn:
            row = conn.execute(
                "SELECT last_seen_at FROM admin_sessions WHERE token_hash=? AND revoked_at IS NULL",
                (_hash_token(token),),
            ).fetchone()
        if row is not None:
            last = float(row["last_seen_at"] or 0.0)
            if last and time.time() - last > idle_timeout_s:
                self.revoke_session(token)
                return None
        return self.resolve_session(token)

    def revoke_session(self, token: str) -> None:
        """撤销会话。**不改回 DELETE**：撤销后要能回答「这个会话是什么时候被下线的」。

        `resolve_session` 已加 `revoked_at IS NULL` 条件，所以语义上等价于删除。
        """
        with closing(self._conn()) as conn:
            conn.execute(
                "UPDATE admin_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                (time.time(), _hash_token(token)),
            )
            conn.commit()

    def revoke_session_by_key(self, user_id: int, key: str) -> bool:
        """按 `session_key` 撤销**本人**的会话。跨用户撤销恒 False（不泄露存在性）。"""
        if not key:
            return False
        now = time.time()
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT token_hash FROM admin_sessions WHERE user_id=? AND revoked_at IS NULL",
                (user_id,),
            ).fetchall()
            target = next((r["token_hash"] for r in rows if r["token_hash"][:16] == key), None)
            if target is None:
                return False
            conn.execute(
                "UPDATE admin_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                (now, target),
            )
            conn.commit()
            return True

    def revoke_all_sessions(self, user_id: int, keep_token: str = "") -> int:
        """撤销某用户的全部会话；`keep_token` 指定的当前会话保留（改密时用）。"""
        now = time.time()
        keep_hash = _hash_token(keep_token) if keep_token else ""
        with closing(self._conn()) as conn:
            if keep_hash:
                cur = conn.execute(
                    """UPDATE admin_sessions SET revoked_at=?
                       WHERE user_id=? AND revoked_at IS NULL AND token_hash<>?""",
                    (now, user_id, keep_hash),
                )
            else:
                cur = conn.execute(
                    "UPDATE admin_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                    (now, user_id),
                )
            conn.commit()
            return int(cur.rowcount)

    def list_sessions(self, user_id: int, current_token: str = "") -> list[dict]:
        """当前用户的活动会话。只下发 `session_key`，永不下发 token 或 token_hash。"""
        now = time.time()
        cur_key = _hash_token(current_token)[:16] if current_token else ""
        with closing(self._conn()) as conn:
            rows = conn.execute(
                """SELECT token_hash, created_at, expires_at, last_seen_at, ip, user_agent
                   FROM admin_sessions
                   WHERE user_id=? AND revoked_at IS NULL AND expires_at>?
                   ORDER BY created_at DESC""",
                (user_id, now),
            ).fetchall()
        return [
            {
                "session_key": r["token_hash"][:16],
                "created_at": float(r["created_at"]),
                "expires_at": float(r["expires_at"]),
                "last_seen_at": float(r["last_seen_at"] or r["created_at"]),
                "ip": r["ip"] or "",
                "user_agent": r["user_agent"] or "",
                "current": r["token_hash"][:16] == cur_key,
            }
            for r in rows
        ]

    # ---------- roles & permissions ----------

    def role_permissions(self, role: str) -> frozenset[str]:
        """某角色的权限点集合。未知角色返回空集（不是异常：删了角色后旧会话仍可登录）。

        超级角色是**读取侧不变量**：`admin` 恒等于目录全量，而不是看表里存了什么。
        理由见 `app/auth/rbac.py::SUPERUSER_ROLE` 的注释——seed 时展开会让新增
        权限点在 admin 身上悄悄缺失，那是「配置变了但没生效」的同型缺陷。
        """
        if role == rbac.SUPERUSER_ROLE:
            return rbac.ALL_PERMISSIONS
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT permission FROM role_permissions WHERE role=?", (role,)
            ).fetchall()
        # 表里可能残留目录外的权限点（历史数据或手工 SQL）：读取时过滤，
        # 让目录始终是唯一事实源。
        return frozenset(r["permission"] for r in rows if r["permission"] in rbac.ALL_PERMISSIONS)

    def permissions_for_role(self, role: str) -> frozenset[str]:
        """同 `role_permissions`，名字更贴近调用方语义（deps 用它做判定）。"""
        return self.role_permissions(role)

    def list_roles(self) -> list[dict]:
        with closing(self._conn()) as conn:
            rows = conn.execute(
                """SELECT r.name, r.label, r.description, r.builtin,
                          (SELECT COUNT(*) FROM users u WHERE u.role=r.name) AS user_count
                   FROM roles r ORDER BY r.builtin DESC, r.name"""
            ).fetchall()
        out = []
        for r in rows:
            # 走 role_permissions 而不是直接查表：超级角色的全量展开与目录过滤
            # 只应在那一处实现，否则两个读路径迟早分叉。
            perms = sorted(self.role_permissions(r["name"]))
            out.append({**dict(r), "permissions": perms})
        return out

    def get_role(self, name: str) -> dict | None:
        for r in self.list_roles():
            if r["name"] == name:
                return r
        return None

    def create_role(
        self, name: str, label: str, description: str = "", permissions: list[str] | None = None
    ) -> None:
        now = time.time()
        with closing(self._conn()) as conn:
            conn.execute(
                "INSERT INTO roles(name, label, description, builtin, created_at) VALUES (?,?,?,0,?)",
                (name, label, description, now),
            )
            for perm in permissions or []:
                conn.execute(
                    "INSERT OR IGNORE INTO role_permissions(role, permission) VALUES (?,?)",
                    (name, perm),
                )
            conn.commit()

    def update_role(
        self,
        name: str,
        label: str | None = None,
        description: str | None = None,
        permissions: list[str] | None = None,
    ) -> bool:
        with closing(self._conn()) as conn:
            cur = conn.execute("SELECT 1 FROM roles WHERE name=?", (name,)).fetchone()
            if cur is None:
                return False
            if label is not None or description is not None:
                sets, params = [], []
                if label is not None:
                    sets.append("label=?")
                    params.append(label)
                if description is not None:
                    sets.append("description=?")
                    params.append(description)
                params.append(name)
                conn.execute(f"UPDATE roles SET {', '.join(sets)} WHERE name=?", params)
            if permissions is not None:
                conn.execute("DELETE FROM role_permissions WHERE role=?", (name,))
                for perm in permissions:
                    conn.execute(
                        "INSERT OR IGNORE INTO role_permissions(role, permission) VALUES (?,?)",
                        (name, perm),
                    )
            conn.commit()
            return True

    def delete_role(self, name: str) -> bool:
        with closing(self._conn()) as conn:
            conn.execute("DELETE FROM role_permissions WHERE role=?", (name,))
            cur = conn.execute("DELETE FROM roles WHERE name=?", (name,))
            conn.commit()
            return int(cur.rowcount) > 0

    def role_exists(self, name: str) -> bool:
        with closing(self._conn()) as conn:
            return conn.execute("SELECT 1 FROM roles WHERE name=?", (name,)).fetchone() is not None

    def user_count_for_role(self, name: str) -> int:
        with closing(self._conn()) as conn:
            return int(
                conn.execute("SELECT COUNT(*) c FROM users WHERE role=?", (name,)).fetchone()["c"]
            )

    def list_permissions(self) -> list[dict]:
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT name, label, group_name, description FROM permissions ORDER BY group_name, name"
            ).fetchall()
        return [dict(r) for r in rows]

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
                    (time.time(), public_owner_id(actor), role, action, target, before,
                     _audit_after(action, after), ip, result),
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
        return [_audit_row(r) for r in rows]

    def query_audit(
        self,
        action: str = "",
        actor: str = "",
        result: str = "",
        q: str = "",
        hours: float = 0,
        page: int = 1,
        size: int = 50,
    ) -> tuple[list[dict], int]:
        """审计查询。所有筛选项都是精确匹配（`q` 除外，它是 target/after 的模糊匹配）。

        为什么 actor 用精确匹配而不是模糊：审计页最常见的动作是「查这个人的全部动作」，
        模糊匹配会把 `u:1` 与 `u:12` 混在一起——那是审计场景里最不能容忍的错误。
        """
        where, params = ["1=1"], []
        if action:
            where.append("action=?")
            params.append(action)
        if actor:
            where.append("public_owner_id(actor)=?")
            params.append(actor)
        if result:
            where.append("result=?")
            params.append(result)
        if q.strip():
            where.append("(target LIKE ? OR public_after(action, after) LIKE ? OR before LIKE ?)")
            like = f"%{q.strip()}%"
            params += [like, like, like]
        if hours and hours > 0:
            where.append("ts >= ?")
            params.append(time.time() - hours * 3600)
        clause = " AND ".join(where)
        with closing(self._conn()) as conn:
            # 筛选与计数也只看脱敏值，避免从历史记录的匹配数量反查 Cookie。
            conn.create_function("public_owner_id", 1, public_owner_id)
            conn.create_function("public_after", 2, _audit_after)
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) c FROM audit_log WHERE {clause}", params
                ).fetchone()["c"]
            )
            rows = conn.execute(
                f"""SELECT * FROM audit_log WHERE {clause}
                    ORDER BY ts DESC LIMIT ? OFFSET ?""",
                params + [size, max(0, (page - 1) * size)],
            ).fetchall()
        return [_audit_row(r) for r in rows], total

    def audit_actions(self) -> list[dict]:
        """审计动作清单（前端下拉）。按出现次数降序，未出现过的动作码不出现在这里。"""
        with closing(self._conn()) as conn:
            rows = conn.execute(
                """SELECT action, COUNT(*) c, MAX(ts) last_ts
                   FROM audit_log GROUP BY action ORDER BY c DESC"""
            ).fetchall()
        return [{"action": r["action"], "count": int(r["c"]), "last_ts": r["last_ts"]} for r in rows]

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
