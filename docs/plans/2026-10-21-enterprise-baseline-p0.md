# 企业级业务基座 P0 实施计划（修订版 v1.1）

> **For agentic workers:** 按 Task 顺序执行，每完成一个 Task 跑一次测试。禁止跳步、禁止 `git add -A`、禁止 `git commit`（工作区有并行会话的未提交改动，由用户统一提交）。
> 关联规格：`docs/specs/2026-10-21-enterprise-baseline.md`
> 校验报告：`docs/specs/2026-10-21-enterprise-baseline-review.md`（本版已修复其中 B1-B13、M1/M3/M4/M8/M9/M10/M12/M14/M15/M16/M17/M18）
> 原 2527 行计划保留作 P1 参考，**不要直接执行**。

**Goal:** 给现有问答系统补上「主体」——匿名/管理员身份、会话归属、管理端点鉴权、审计、PII 脱敏，算法层零改动。

**Architecture:** 新增 `app/security/`（PII）与 `app/auth/`（用户、令牌、审计）；`app/api/runtime.py` 承载共享单例；`admin.py` 只保留管理端点并整体挂 `require_admin`；`chat` 端点迁到 `app/api/chat.py`，`/api/health`、`/api/article` 迁到 `public.py`；前端加登录页与守卫。

**Tech Stack:** FastAPI · SQLite（WAL）· 标准库 `hashlib.scrypt`/`secrets`/`hmac` · Vue 3。**不新增任何依赖。**

---

## 执行前必读

1. **禁止修改** `app/loop/`、`app/verify/`、`app/retrieval/` 内部实现。
2. **禁止修改** `app/api/monitor.py`、`app/observe/` 内部；只在 `server.py` 挂载时加 `dependencies=[Depends(require_admin)]`。
3. 只 `git add` 本 Task 列出的文件；不 commit、不 `git checkout --`、不 `git stash`。
4. 测试必须离线：`CIVIL_QA_OFFLINE=1` 由 conftest 注入，新增测试不得出网。
5. 前端构建只能用 `python scripts/build_web.py`（esbuild 在中文路径下报 winapi error #5）。
6. 解释器：`D:/ProgramData/anaconda3/envs/civil-qa/python.exe`。

**统一命令**

```bash
cd /d/work/毕设
PY="D:/ProgramData/anaconda3/envs/civil-qa/python.exe"
$PY -m pytest -q
```

---

## Task 1: 配置段 + PII 脱敏

**Files:**
- Modify: `app/config.py`
- Modify: `config.yaml`
- Create: `app/security/__init__.py`
- Create: `app/security/pii.py`
- Create: `tests/test_pii.py`

### Step 1: 先写失败测试

`tests/test_pii.py`：

```python
from app.security.pii import mask


def test_mask_phone():
    out, kinds = mask("我手机13800138000，随时联系")
    assert out == "我手机[手机号]，随时联系"
    assert kinds == ["手机号"]


def test_mask_id_card_with_valid_checksum():
    # 11010519491231002X 是校验位合法的样例号
    out, kinds = mask("身份证11010519491231002X请核对")
    assert "[身份证号]" in out
    assert "11010519491231002X" not in out
    assert "身份证号" in kinds


def test_mask_amount_is_not_phone():
    out, _ = mask("借款本金13500000000元，到期未还")
    assert out == "借款本金13500000000元，到期未还"


def test_mask_case_number_untouched():
    out, _ = mask("案号（2021）京0105民初12345号")
    assert out == "案号（2021）京0105民初12345号"


def test_bank_card_not_misjudged_as_id_card():
    out, kinds = mask("卡号622202123456789012")
    assert out == "卡号[银行卡号]"
    assert kinds == ["银行卡号"]


def test_mask_email_and_plain_text():
    out, kinds = mask("邮箱 zhangsan@example.com")
    assert out == "邮箱 [邮箱]"
    assert kinds == ["邮箱"]
    assert mask("房东不退押金怎么办？") == ("房东不退押金怎么办？", [])


def test_mask_does_not_leak_original_in_types():
    out, kinds = mask("13800138000")
    assert out == "[手机号]"
    assert all(not k.isdigit() for k in kinds)
```

### Step 2: 运行确认失败

```bash
$PY -m pytest tests/test_pii.py -q
```
Expected: `ModuleNotFoundError: No module named 'app.security'`

### Step 3: 实现

`app/security/__init__.py`：

```python
"""安全能力：PII 脱敏等确定性规则。"""
```

`app/security/pii.py`：

```python
"""PII 脱敏：只处理有稳定格式的强标识。

姓名不做：正则无法可靠区分「张三」与「本人/相对人」，误杀会破坏法律语义。
身份证先过 mod 11-2 校验位，避免 18 位银行卡被误判为身份证。
手机号前后排除金额单位，避免「13500000000元」被当成号码。
"""
from __future__ import annotations

import re

_ID_CARD = re.compile(r"(?<![0-9])\d{17}[\dXx](?![0-9])")
_BANK_CARD = re.compile(r"(?<![0-9])\d{16,19}(?![0-9])")
_PHONE = re.compile(r"(?<![\d.万亿千百十])1[3-9]\d{9}(?![\d.万亿千百十元])")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CODES = "10X98765432"


def _valid_id_card(text: str) -> bool:
    if len(text) != 18:
        return False
    total = 0
    for i in range(17):
        ch = text[i]
        if not ch.isdigit():
            return False
        total += int(ch) * _ID_WEIGHTS[i]
    return _ID_CODES[total % 11] == text[17].upper()


def mask(text: str) -> tuple[str, list[str]]:
    """返回 (脱敏文本, 命中类型列表)。类型列表不含原值。"""
    if not text:
        return text, []
    kinds: list[str] = []
    out = text

    def apply(pattern: re.Pattern[str], label: str, validator=None) -> None:
        nonlocal out

        def repl(m: re.Match[str]) -> str:
            raw = m.group(0)
            if validator is not None and not validator(raw):
                return raw
            if label not in kinds:
                kinds.append(label)
            return f"[{label}]"

        out = pattern.sub(repl, out)

    apply(_ID_CARD, "身份证号", _valid_id_card)
    apply(_BANK_CARD, "银行卡号")
    apply(_PHONE, "手机号")
    apply(_EMAIL, "邮箱")
    return out, kinds
```

`app/config.py` 增加两个 dataclass（放在 `VerifyConfig` 之后）：

```python
@dataclass
class SecurityConfig:
    mask_pii: bool = True
    store_masked: bool = True


@dataclass
class AuthConfig:
    enabled: bool = True
    db_path: str = "data/auth.db"
    session_ttl_s: int = 28800
    bootstrap_user: str = "admin"
    bootstrap_password: str = ""
```

`Config` 增加字段：

```python
    security: SecurityConfig = field(default_factory=SecurityConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
```

`load_config` 在 `return cfg` 之前插入：

```python
    cfg.auth.bootstrap_user = os.getenv("CIVIL_QA_ADMIN_USER", cfg.auth.bootstrap_user)
    cfg.auth.bootstrap_password = os.getenv("CIVIL_QA_ADMIN_PASSWORD", cfg.auth.bootstrap_password)
    cfg.auth.db_path = os.getenv("CIVIL_QA_AUTH_DB", cfg.auth.db_path)
    auth_switch = os.getenv("CIVIL_QA_AUTH")
    if auth_switch is not None:
        cfg.auth.enabled = auth_switch.strip().lower() not in {"0", "false", "no", "off"}
    pii_switch = os.getenv("CIVIL_QA_MASK_PII")
    if pii_switch is not None:
        cfg.security.mask_pii = pii_switch.strip().lower() not in {"0", "false", "no", "off"}
```

`config.yaml` 末尾追加：

```yaml
auth:
  enabled: true                 # 关闭仅用于单机离线演示；测试通过环境变量控制
  db_path: data/auth.db
  session_ttl_s: 28800          # 管理端登录有效期（秒）
  bootstrap_user: admin
  bootstrap_password: ""        # 留空则首次启动随机生成并写入 data/bootstrap_admin.txt

security:
  mask_pii: true                # 入模前脱敏手机号/身份证/银行卡/邮箱
  store_masked: true            # 落库存脱敏文本，原文不落库
```

### Step 4: 跑测试

```bash
$PY -m pytest tests/test_pii.py -q
```
Expected: 7 passed

### Step 5: 回归

```bash
$PY -m pytest tests/test_parser.py tests/test_retrieval.py -q
```
Expected: 全绿（配置新增字段不影响既有逻辑）

---

## Task 2: AuthStore（用户 / 令牌 / 审计）

**Files:**
- Create: `app/auth/__init__.py`
- Create: `app/auth/store.py`
- Create: `tests/test_auth_store.py`

### Step 1: 写失败测试

`tests/test_auth_store.py`：

```python
import time

from app.auth.store import AuthStore


def _store(tmp_path):
    return AuthStore(tmp_path / "auth.db")


def test_password_roundtrip(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("alice", "s3cret", role="admin")
    assert s.verify_login("alice", "s3cret")["id"] == uid
    assert s.verify_login("alice", "wrong") is None


def test_bootstrap_is_idempotent(tmp_path):
    s = _store(tmp_path)
    s.ensure_bootstrap("admin", "p1")
    s.ensure_bootstrap("admin", "p2")
    assert s.count_users() == 1
    assert s.verify_login("admin", "p1") is not None


def test_session_lifecycle(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("bob", "pw")
    token, expires = s.create_session(uid, ttl_s=60, ip="127.0.0.1")
    user = s.resolve_session(token)
    assert user["username"] == "bob"
    assert expires > time.time()

    s.revoke_session(token)
    assert s.resolve_session(token) is None


def test_expired_session_rejected(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("carol", "pw")
    token, _ = s.create_session(uid, ttl_s=-1)
    assert s.resolve_session(token) is None


def test_token_stored_hashed(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("dave", "pw")
    token, _ = s.create_session(uid, ttl_s=60)
    rows = s._conn().execute("SELECT token_hash FROM admin_sessions").fetchall()
    assert rows[0]["token_hash"] != token


def test_disable_user_invalidates_session(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("erin", "pw")
    token, _ = s.create_session(uid, ttl_s=60)
    s.set_disabled(uid, True)
    assert s.resolve_session(token) is None


def test_migrate_owner_moves_only_source(tmp_path):
    s = _store(tmp_path)
    assert s.migrate_owner("a_old", "u:1") == 0
```

### Step 2: 确认失败

```bash
$PY -m pytest tests/test_auth_store.py -q
```
Expected: `ModuleNotFoundError: No module named 'app.auth'`

### Step 3: 实现

`app/auth/__init__.py`：

```python
"""身份层：用户、管理端会话令牌、审计。"""
```

`app/auth/store.py`：

```python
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
"""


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
            conn.executescript(SCHEMA)
            conn.commit()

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
```

### Step 4: 跑测试

```bash
$PY -m pytest tests/test_auth_store.py -q
```
Expected: 7 passed（scrypt 单次约 0.3s，整文件约 5s）

---

## Task 3: 运行时抽离 + 身份中间件 + 路由拆分

**Files:**
- Create: `app/api/runtime.py`
- Create: `app/auth/deps.py`
- Create: `app/api/public.py`
- Create: `app/api/auth.py`
- Create: `app/api/chat.py`
- Modify: `app/api/admin.py`
- Modify: `app/api/server.py`
- Modify: `tests/conftest.py`
- Create: `tests/test_auth_api.py`

### Step 1: runtime.py

```python
"""API 层的共享单例：配置、检索器、会话库、AuthStore、Engine 工厂。

admin / chat / auth / deps 全部从这里取，避免模块间循环导入。
"""
from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any

from ..auth.store import AuthStore
from ..chat.store import ChatStore
from ..config import Config, load_config
from ..loop.driver import FakeDriver, build_driver
from ..loop.engine import Engine
from ..retrieval.hybrid import Retriever

ROOT = Path(__file__).resolve().parent.parent.parent

_state: dict[str, Any] = {
    "cfg": load_config(),
    "retriever": None,
    "store": None,
    "auth": None,
}
_retriever_lock = threading.RLock()
run_lock = threading.Lock()

_last_denied: dict[str, float] = {}
_denied_lock = threading.Lock()


def cfg() -> Config:
    return _state["cfg"]


def retriever() -> Retriever:
    r = _state["retriever"]
    if r is not None:
        return r
    with _retriever_lock:
        if _state["retriever"] is None:
            _state["retriever"] = Retriever(cfg())
        return _state["retriever"]


def reset_retriever() -> None:
    with _retriever_lock:
        _state["retriever"] = None


def store() -> ChatStore:
    if _state["store"] is None:
        path = Path(cfg().corpus.index_dir).parent / "sessions.db"
        _state["store"] = ChatStore(path if path.is_absolute() else ROOT / path)
    return _state["store"]


def auth() -> AuthStore:
    if _state["auth"] is None:
        path = Path(cfg().auth.db_path)
        if not path.is_absolute():
            path = ROOT / path
        _state["auth"] = AuthStore(path)
    return _state["auth"]


def reset_auth() -> None:
    _state["auth"] = None


def make_engine(mode: str | None = None, overrides: dict | None = None) -> Engine:
    c = copy.deepcopy(cfg())
    if overrides:
        for k, v in overrides.items():
            section, _, field = k.partition(".")
            if field and hasattr(c, section):
                setattr(getattr(c, section), field, v)
    if mode and mode != "auto":
        c.llm.provider = "fake"
        c.llm.fake_mode = mode  # type: ignore[attr-defined]
        driver = FakeDriver(mode=mode)
    else:
        driver = build_driver(c)
    return Engine(c, retriever=retriever(), driver=driver)


def sse(obj: dict) -> str:
    import json

    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def note_denied(key: str, ttl: float = 60.0) -> bool:
    """401/403 审计去重：同一 IP+路径 60 秒内只记一次。返回是否应记录。"""
    now = __import__("time").time()
    with _denied_lock:
        last = _last_denied.get(key, 0.0)
        if now - last < ttl:
            return False
        _last_denied[key] = now
        if len(_last_denied) > 5000:
            _last_denied.clear()
            _last_denied[key] = now
        return True
```

> `store()` 的路径：`cfg().corpus.index_dir` 是 `data/index`，`parent` 得 `data`，拼 `sessions.db`。若 `index_dir` 被改成绝对路径，`Path(...).parent / "sessions.db"` 也是绝对路径，判断已覆盖。

### Step 2: deps.py

```python
"""FastAPI 依赖：匿名 owner 与管理员身份。

身份由 server.py 的中间件写入 request.state，依赖只做读取与校验，
工具/路由内部不信任任何外部传入的身份参数。
"""
from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request

from ..config import load_config
from .store import AuthStore

OWNER_COOKIE = "civilqa_owner"
ADMIN_COOKIE = "civilqa_admin"
OWNER_MAX_AGE = 31536000

_store: AuthStore | None = None
_lock = threading.Lock()
_login_fails: dict[str, list[float]] = {}
_fail_lock = threading.Lock()


def auth_store() -> AuthStore:
    global _store
    if _store is not None:
        return _store
    with _lock:
        if _store is not None:
            return _store
        cfg = load_config()
        path = Path(cfg.auth.db_path)
        if not path.is_absolute():
            path = Path(__file__).resolve().parent.parent.parent / path
        store = AuthStore(path)
        user = cfg.auth.bootstrap_user or "admin"
        pwd = cfg.auth.bootstrap_password
        generated = not pwd
        if generated:
            pwd = secrets.token_urlsafe(12)
        store.ensure_bootstrap(user, pwd)
        if generated and store.count_users() == 1:
            out = path.parent / "bootstrap_admin.txt"
            out.write_text(f"{user}\n{pwd}\n", encoding="utf-8")
            try:
                os.chmod(out, 0o600)
            except OSError:
                pass
            print(f"[auth] 已生成管理员初始凭证：{user} / {pwd}（同时写入 {out}）", flush=True)
        _store = store
        return _store


def reset_auth_store() -> None:
    """仅测试使用。"""
    global _store
    with _lock:
        _store = None


def new_owner_id() -> str:
    return "a_" + secrets.token_hex(16)


def owner_cookie_kwargs() -> dict:
    return {"max_age": OWNER_MAX_AGE, "httponly": True, "samesite": "lax", "path": "/"}


def admin_cookie_kwargs(ttl_s: int) -> dict:
    return {"max_age": ttl_s, "httponly": True, "samesite": "lax", "path": "/"}


def require_owner(request: Request) -> str:
    owner = getattr(request.state, "owner_id", "")
    if not owner:
        raise HTTPException(401, "身份未初始化")
    return owner


def require_admin(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user:
        _audit_denied(request, "未登录")
        raise HTTPException(401, "未登录或登录已过期")
    if user.get("role") != "admin":
        _audit_denied(request, "无权限")
        raise HTTPException(403, "无权限")
    return user


def _audit_denied(request: Request, reason: str) -> None:
    from ..api.runtime import note_denied

    ip = request.client.host if request.client else "unknown"
    if not note_denied(f"{ip}:{request.url.path}"):
        return
    user = getattr(request.state, "user", None)
    auth_store().audit(
        "access.denied",
        actor=f"u:{user['id']}" if user else getattr(request.state, "owner_id", "anon"),
        role=user.get("role", "anon") if user else "anon",
        target=request.url.path,
        after=reason,
        ip=ip,
        result="denied",
    )


def login_guard(ip: str) -> None:
    """同一 IP 5 分钟内失败 5 次，第 6 次起拒绝。"""
    now = time.time()
    with _fail_lock:
        bucket = [t for t in _login_fails.get(ip, []) if now - t < 300]
        if len(bucket) >= 5:
            _login_fails[ip] = bucket
            raise HTTPException(429, "登录失败次数过多，请 5 分钟后再试")
        _login_fails[ip] = bucket


def login_failed(ip: str) -> None:
    with _fail_lock:
        _login_fails.setdefault(ip, []).append(time.time())


def login_succeeded(ip: str) -> None:
    with _fail_lock:
        _login_fails.pop(ip, None)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
```

> `run_lock` 保留在 runtime，`admin.ask` 与 `eval_run` 继续串行，P0 不改并发模型。

### Step 3: 中间件（server.py）

```python
"""Web 服务入口：挂载身份中间件、各路由与 Vue 前端。"""
from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..auth.deps import (
    ADMIN_COOKIE,
    OWNER_COOKIE,
    admin_cookie_kwargs,
    auth_store,
    new_owner_id,
    owner_cookie_kwargs,
    require_admin,
)
from .admin import router as admin_router
from .auth import router as auth_router
from .chat import router as chat_router
from .monitor import router as monitor_router
from .public import router as public_router

ROOT = Path(__file__).resolve().parent.parent.parent
DIST = ROOT / "web" / "dist"

app = FastAPI(title="民法典民事法律智能问答系统", version="0.3.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def identity_middleware(request, call_next):
    if not request.url.path.startswith("/api"):
        return await call_next(request)

    owner = request.cookies.get(OWNER_COOKIE, "")
    issued = False
    if not owner.startswith("a_"):
        owner = new_owner_id()
        issued = True

    token = request.cookies.get(ADMIN_COOKIE, "")
    user = None
    if token:
        try:
            user = auth_store().resolve_session(token)
        except Exception:  # noqa: BLE001 身份解析失败按未登录处理
            user = None

    request.state.owner_id = f"u:{user['id']}" if user else owner
    request.state.anon_owner = owner
    request.state.user = user

    response = await call_next(request)
    if issued:
        response.set_cookie(OWNER_COOKIE, owner, **owner_cookie_kwargs())
    return response


app.include_router(public_router)
app.include_router(auth_router)
app.include_router(chat_router)
app.include_router(admin_router)
app.include_router(monitor_router, dependencies=[Depends(require_admin)])

if (DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(DIST / "assets")), name="assets")


@app.get("/{full_path:path}")
def spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(404, "not found")
    target = DIST / full_path
    if full_path and target.is_file():
        return FileResponse(target)
    index = DIST / "index.html"
    if not index.exists():
        raise HTTPException(503, "前端未构建：请在 web/ 下执行 npm install && npm run build")
    return FileResponse(index)
```

### Step 4: public.py

```python
"""公开端点：健康检查与条文详情（问答页引用核验需要匿名可读）。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..corpus.db import connect as db_connect
from .runtime import cfg, retriever

router = APIRouter(prefix="/api", tags=["public"])


@router.get("/health")
def health() -> dict:
    c = cfg()
    return {
        "ok": True,
        "index_exists": c.index_path.exists(),
        "provider": c.llm.provider,
        "model": c.llm.model,
        "articles": len(retriever().articles) if c.index_path.exists() else 0,
        "auth_enabled": bool(c.auth.enabled),
    }


@router.get("/article")
def get_article(id: str) -> dict:
    c = cfg()
    conn = db_connect(c.db_path)
    try:
        row = conn.execute("SELECT * FROM articles WHERE id = ?", (id,)).fetchone()
        if not row:
            raise HTTPException(404, "条文不存在")
        return dict(row)
    finally:
        conn.close()
```

> `health` 里的 `c.auth` 是多余的属性访问，删掉，保留 `auth_enabled` 一行即可。

### Step 5: auth.py（登录 / 登出 / me）

```python
"""身份端点：登录、登出、当前用户。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..auth.deps import (
    ADMIN_COOKIE,
    admin_cookie_kwargs,
    auth_store,
    login_failed,
    login_guard,
    login_succeeded,
    new_owner_id,
    owner_cookie_kwargs,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginReq(BaseModel):
    username: str
    password: str


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/login")
def login(req: LoginReq, request: Request):
    ip = _ip(request)
    login_guard(ip)
    user = auth_store().verify_login(req.username, req.password)
    if not user:
        login_failed(ip)
        auth_store().audit(
            "auth.login.fail", actor="anon", role="anon", target=req.username, ip=ip, result="denied"
        )
        raise HTTPException(401, "用户名或密码错误")

    login_succeeded(ip)
    ttl = 28800
    from ..api.runtime import cfg as _cfg

    ttl = int(_cfg().auth.session_ttl_s)
    token, expires = auth_store().create_session(
        user["id"], ttl_s=ttl, ip=ip, user_agent=request.headers.get("user-agent", "")
    )

    # 把当前浏览器的匿名会话迁到该用户；来源只允许中间件写入的 a_ 值
    anon = getattr(request.state, "anon_owner", "")
    migrated = 0
    if anon.startswith("a_"):
        from ..api.runtime import store as _store

        migrated = _store().migrate_owner(anon, f"u:{user['id']}")

    auth_store().audit(
        "auth.login.success", actor=f"u:{user['id']}", role=user["role"], ip=ip, result="ok"
    )

    resp = JSONResponse(
        {
            "user": {"id": user["id"], "username": user["username"], "role": user["role"]},
            "expires_at": expires,
            "migrated_sessions": migrated,
        }
    )
    resp.set_cookie(ADMIN_COOKIE, token, **admin_cookie_kwargs(ttl))
    resp.set_cookie(OWNER_COOKIE, new_owner_id(), **owner_cookie_kwargs())
    return resp


@router.post("/logout")
def logout(request: Request):
    token = request.cookies.get(ADMIN_COOKIE, "")
    if token:
        auth_store().revoke_session(token)
    user = getattr(request.state, "user", None)
    auth_store().audit(
        "auth.logout",
        actor=f"u:{user['id']}" if user else "anon",
        role=user.get("role", "anon") if user else "anon",
        ip=_ip(request),
        result="ok",
    )
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(ADMIN_COOKIE, path="/")
    return resp


@router.get("/me")
def me(request: Request):
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "未登录")
    return {"user": user}
```

### Step 6: chat.py（用户端，含 PII 接线）

```python
"""用户端多轮问答：仅要求 owner 身份，匿名可用。"""
from __future__ import annotations

import queue
import threading

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..auth.deps import require_owner
from ..security.pii import mask
from .runtime import cfg, make_engine, run_lock, sse, store

router = APIRouter(prefix="/api", tags=["chat"])

_EVENTS = {"intent", "decision", "search", "evidence_delta", "verify", "gate_triggered", "blocked"}


class ChatReq(BaseModel):
    question: str
    session_id: str | None = None
    mode: str = "auto"


def _mask(text: str) -> tuple[str, list[str]]:
    return mask(text) if cfg().security.mask_pii else (text, [])


def _mask_history(history: list[dict]) -> list[dict]:
    if not cfg().security.mask_pii:
        return history
    return [{**m, "content": mask(m.get("content", ""))[0]} for m in history]


def _resolve_session(sid: str | None, question: str, owner: str) -> str:
    st = store()
    if sid:
        if not st.owns(sid, owner):
            # 不泄露会话是否存在
            raise HTTPException(404, "会话不存在")
        return sid
    return st.create(title=question, owner_id=owner)


def _meta(res, pii_types: list[str]) -> dict:
    meta = {
        "status": res.status,
        "rounds": res.rounds,
        "tokens": res.tokens,
        "checks": res.checks,
        "trace_id": res.trace_id,
    }
    if pii_types:
        meta["pii_types"] = pii_types
    return meta


@router.post("/chat")
def chat(req: ChatReq, request: Request) -> dict:
    owner = require_owner(request)
    question, pii_types = _mask(req.question)
    sid = _resolve_session(req.session_id, req.question, owner)
    history = _mask_history(store().history(sid, max_turns=5))
    store().append(sid, "user", question)
    with run_lock:
        res = make_engine(req.mode).run(question, session_id=sid, history=history)
    answer, _ = _mask(res.answer)
    message_id = store().append(
        sid, "assistant", answer, [c.to_dict() for c in res.citations], _meta(res, pii_types)
    )
    return {"session_id": sid, "message_id": message_id, "result": res.to_dict()}


@router.get("/chat/stream")
def chat_stream(question: str, request: Request, session_id: str = "", mode: str = "auto") -> StreamingResponse:
    owner = require_owner(request)
    q_text, pii_types = _mask(question)
    sid = _resolve_session(session_id or None, question, owner)
    history = _mask_history(store().history(sid, max_turns=5))
    store().append(sid, "user", q_text)

    def gen():
        q: queue.Queue = queue.Queue()

        def sink(rec: dict) -> None:
            if rec.get("event") in _EVENTS:
                q.put({"type": "event", "event": rec.get("event"), "data": rec})

        def work() -> None:
            try:
                with run_lock:
                    res = make_engine(mode).run(q_text, session_id=sid, history=history, on_event=sink)
                answer, _ = _mask(res.answer)
                message_id = store().append(
                    sid, "assistant", answer, [c.to_dict() for c in res.citations], _meta(res, pii_types)
                )
                q.put({"type": "result", "data": {**res.to_dict(), "session_id": sid, "message_id": message_id}})
            except Exception as e:  # noqa: BLE001
                q.put({"type": "error", "message": str(e)})
            finally:
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        yield sse({"type": "start", "session_id": sid})
        while True:
            try:
                item = q.get(timeout=15)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if item is None:
                break
            yield sse(item)
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@router.get("/chat/session")
def chat_session(session_id: str, request: Request) -> dict:
    owner = require_owner(request)
    if not store().owns(session_id, owner):
        raise HTTPException(404, "会话不存在")
    return {"session_id": session_id, "messages": store().messages(session_id)}


@router.get("/chat/sessions")
def chat_sessions(request: Request, limit: int = 30) -> dict:
    owner = require_owner(request)
    return {"sessions": store().recent(limit, owner_id=owner)}
```

> `store()` 走 runtime 单例；Task 4 给 `ChatStore` 加 `owns/create(owner_id)/recent(owner_id)/migrate_owner`。

### Step 7: 改造 admin.py

1. 删除文件内这些定义：`_state`、`_lock`、`_store`、`_cfg`、`_retriever`、`_reset_retriever`、`_make_engine`、`ChatReq`、`_resolve_session`、`chat`、`chat_stream`、`chat_session`、`chat_sessions`、`_sse`（迁到 runtime）。
2. **保留** `ask`、`ask_stream`、`AskReq`、`eval_run`、`eval_questions`、`traces`、`trace`、`config`、`reload`、`stats`、`articles`、`parts`、`scenarios`。
3. 文件头替换为：

```python
"""管理端接口：语料浏览、检索调试、评测、轨迹、配置。全部要求管理员身份。"""
from __future__ import annotations

import copy
import json
import queue
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..auth.deps import auth_store, require_admin
from ..chat.store import ChatStore
from ..config import Config, load_config
from ..corpus.db import connect as db_connect
from ..corpus.db import stats as db_stats
from ..eval import run_eval
from ..loop.driver import FakeDriver, build_driver
from ..loop.engine import Engine
from ..retrieval.hybrid import Retriever
from ..retrieval.understanding import analyze
from ..security.pii import mask
from .runtime import cfg as _cfg
from .runtime import make_engine as _make_engine
from .runtime import reset_retriever as _reset_retriever
from .runtime import retriever as _retriever
from .runtime import run_lock as _lock
from .runtime import sse as _sse

ROOT = Path(__file__).resolve().parent.parent.parent
router = APIRouter(prefix="/api", tags=["admin"], dependencies=[Depends(require_admin)])
```

4. `ask` 与 `ask_stream` 的 PII 接线：

```python
@router.post("/ask")
def ask(req: AskReq, request: Request) -> dict:
    question = req.question
    if _cfg().security.mask_pii:
        question = mask(question)[0]
    with _lock:
        res = _make_engine(req.mode, req.overrides).run(question)
    return res.to_dict()
```

`ask_stream` 内同样在 `run(question)` 前替换为脱敏文本（变量名 `question` 直接覆盖）。

5. `put_config` 在 `persist=True` 时剔除 bootstrap 密码与 key：

```python
    if body.persist:
        data = asdict(cfg)
        data["llm"].pop("api_key", None)
        if isinstance(data.get("nvidia"), dict):
            data["nvidia"].pop("api_key", None)
        if isinstance(data.get("auth"), dict):
            data["auth"].pop("bootstrap_password", None)
```

6. `put_config` 变更后写审计：

```python
    auth_store().audit(
        "config.update",
        actor=f"u:{request.state.user['id']}",
        role=request.state.user["role"],
        target="config.yaml" if body.persist else "memory",
        before=json.dumps(before, ensure_ascii=False),
        after=json.dumps(applied, ensure_ascii=False),
        ip=request.client.host if request.client else "",
        result="ok",
    )
```

`before` 在循环前采集：`before = {k: getattr(getattr(cfg, k.split(".")[0]), k.split(".")[1]) for k in body.patch if "." in k and hasattr(getattr(cfg, k.split(".")[0], None), k.split(".")[1])}`。

7. `reload` 写审计：

```python
@router.post("/reload")
def reload_index(request: Request) -> dict:
    _reset_retriever()
    auth_store().audit(
        "index.reload", actor=f"u:{request.state.user['id']}", role=request.state.user["role"],
        ip=request.client.host if request.client else "", result="ok",
    )
    return {"ok": True, "articles": len(_retriever().articles)}
```

### Step 8: conftest 适配

`tests/conftest.py` 顶部（在 `import` 之前）追加：

```python
os.environ.setdefault("CIVIL_QA_ADMIN_PASSWORD", "test-pass-123")
os.environ.setdefault("CIVIL_QA_AUTH_DB", str(ROOT / "tests" / "_tmp" / f"auth-{os.getpid()}.db"))
```

文件末尾追加：

```python
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="session")
def admin_client():
    from app.api.server import app

    client = TestClient(app)
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "test-pass-123"})
    assert resp.status_code == 200, resp.text
    return client


@pytest.fixture(scope="session")
def anon_client():
    from app.api.server import app

    return TestClient(app)
```

### Step 9: 新增鉴权测试

`tests/test_auth_api.py`：

```python
def test_health_is_public(anon_client):
    assert anon_client.get("/api/health").status_code == 200


def test_article_is_public(anon_client):
    r = anon_client.get("/api/article", params={"id": "《民法典》#第577条"})
    assert r.status_code == 200


def test_admin_endpoint_requires_login(anon_client):
    assert anon_client.get("/api/stats").status_code == 401
    assert anon_client.get("/api/config").status_code == 401
    assert anon_client.get("/api/monitor/status").status_code == 401


def test_login_sets_httponly_cookie(anon_client):
    r = anon_client.post("/api/auth/login", json={"username": "admin", "password": "test-pass-123"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "civilqa_admin=" in cookie and "httponly" in cookie


def test_wrong_password_rejected(anon_client):
    r = anon_client.post("/api/auth/login", json={"username": "admin", "password": "nope"})
    assert r.status_code == 401
    assert "用户名或密码错误" in r.json()["detail"]


def test_admin_can_read_stats(admin_client):
    assert admin_client.get("/api/stats").status_code == 200


def test_me_returns_admin(admin_client):
    body = admin_client.get("/api/auth/me").json()
    assert body["user"]["role"] == "admin"


def test_chat_works_without_login(anon_client):
    r = anon_client.post("/api/chat", json={"question": "定金和订金有什么区别？", "mode": "normal"})
    assert r.status_code == 200
    assert r.json()["result"]["status"] == "passed"
```

### Step 10: 跑测试

```bash
$PY -m pytest tests/test_auth_api.py tests/test_api.py -q
```
Expected: 前 8 条通过；`test_api.py` 因管理端点现在要求登录会 401 —— 下一步修。

### Step 11: 修 test_api.py

把 `client` fixture 改为使用 `admin_client`（管理端点用例），匿名用例改用 `anon_client`。具体：文件顶部删除本地 `client` fixture，把每个测试函数的 `client` 参数改名为 `admin_client`；`test_chat_multi_turn` 用 `anon_client`。

### Step 12: 修 test_observe.py

定位匿名访问 `/api/monitor/*` 的用例（约 224 行），把 `client` 改为 `admin_client` 并接收 fixture；若该文件自建 `TestClient(app)`，改为使用 conftest 的 `admin_client`。

```bash
$PY -m pytest tests/test_observe.py -q
```
Expected: 全绿

---

## Task 4: 会话归属（ChatStore 迁移）

**Files:**
- Modify: `app/chat/store.py`
- Create: `tests/test_ownership.py`

### Step 1: 写失败测试

```python
from app.chat.store import ChatStore


def test_legacy_db_migrates(tmp_path):
    import sqlite3

    path = tmp_path / "sessions.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, created_at REAL, updated_at REAL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
            role TEXT NOT NULL, content TEXT NOT NULL, citations TEXT, meta TEXT, created_at REAL);
        INSERT INTO sessions VALUES ('old1','历史会话',1,1);
        """
    )
    conn.commit()
    conn.close()

    st = ChatStore(path)
    assert st.owns("old1", "u:1") is True
    assert st.owns("old1", "a_other") is False
    st.append("old1", "user", "还能写吗")
    assert len(st.messages("old1")) == 1


def test_owner_isolation(tmp_path):
    st = ChatStore(tmp_path / "s.db")
    sid = st.create("问题", owner_id="a_1")
    assert st.owns(sid, "a_1") is True
    assert st.owns(sid, "a_2") is False
    assert [s["id"] for s in st.recent(10, owner_id="a_2")] == []


def test_append_returns_message_id(tmp_path):
    st = ChatStore(tmp_path / "s.db")
    sid = st.create("q", owner_id="a_1")
    mid = st.append(sid, "assistant", "答", [], {})
    assert isinstance(mid, int) and mid > 0


def test_messages_include_id_and_masked_meta(tmp_path):
    st = ChatStore(tmp_path / "s.db")
    sid = st.create("q", owner_id="a_1")
    st.append(sid, "user", "手机[手机号]", [], {"pii_types": ["手机号"]})
    msgs = st.messages(sid)
    assert "id" in msgs[0]
    assert msgs[0]["meta"]["pii_types"] == ["手机号"]


def test_migrate_owner(tmp_path):
    st = ChatStore(tmp_path / "s.db")
    sid = st.create("q", owner_id="a_1")
    assert st.migrate_owner("a_1", "u:9") == 1
    assert st.owns(sid, "u:9") is True
    assert st.owns(sid, "a_1") is False
```

### Step 2: 实现

`app/chat/store.py` 改动：

1. `SCHEMA` **保持原样**（不加 owner_id 列，避免旧库建索引失败）。
2. `__init__`：

```python
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)
```

3. 新增：

```python
    def _migrate(self, conn: sqlite3.Connection) -> None:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        if "owner_id" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_owner ON sessions(owner_id, updated_at DESC)"
        )
        conn.commit()
```

4. `create`：

```python
    def create(self, title: str = "", owner_id: str = "") -> str:
        sid = uuid.uuid4().hex[:12]
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO sessions(id, title, owner_id, created_at, updated_at) VALUES (?,?,?,?,?)",
                (sid, title[:60], owner_id, now, now),
            )
        return sid
```

5. `append` 返回 int：

```python
    def append(self, sid, role, content, citations=None, meta=None) -> int:
        now = time.time()
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO messages(session_id, role, content, citations, meta, created_at) VALUES (?,?,?,?,?,?)",
                (sid, role, content, json.dumps(citations or [], ensure_ascii=False),
                 json.dumps(meta or {}, ensure_ascii=False), now),
            )
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
            return int(cur.lastrowid)
```

6. `messages` 的 SELECT 加 `id`，输出加 `"message_id": r["id"]`。
7. 新增 `owns` 与 `migrate_owner`：

```python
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
        if not old_owner or old_owner == new_owner:
            return 0
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE sessions SET owner_id=? WHERE owner_id=?", (new_owner, old_owner)
            )
            conn.commit()
            return int(cur.rowcount)
```

8. `recent`：

```python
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
```

9. `_conn` 加 `timeout=10` + `busy_timeout`：

```python
    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn
```

### Step 3: 跑测试

```bash
$PY -m pytest tests/test_ownership.py tests/test_api.py -q
```
Expected: 全绿

---

## Task 5: 审计补全 + 越权测试

**Files:**
- Modify: `tests/test_auth_api.py`
- Create: `tests/test_audit.py`

### Step 1: 越权隔离测试

在 `tests/test_auth_api.py` 追加：

```python
def test_cannot_read_other_owner_session(anon_client):
    r1 = anon_client.post("/api/chat", json={"question": "押金不退怎么办", "mode": "normal"})
    sid = r1.json()["session_id"]

    from fastapi.testclient import TestClient
    from app.api.server import app

    stranger = TestClient(app)
    assert stranger.get("/api/chat/session", params={"session_id": sid}).status_code == 404
    assert stranger.post(
        "/api/chat", json={"question": "继续", "session_id": sid, "mode": "normal"}
    ).status_code == 404


def test_sessions_list_is_scoped(anon_client):
    anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"})
    from fastapi.testclient import TestClient
    from app.api.server import app

    stranger = TestClient(app)
    assert stranger.get("/api/chat/sessions").json()["sessions"] == []
```

### Step 2: 审计测试

```python
def test_config_update_is_audited(admin_client):
    r = admin_client.put("/api/config", json={"patch": {"loop.max_turns": 8}, "persist": False})
    assert r.status_code == 200

    from app.auth.deps import auth_store

    rows = [x for x in auth_store().recent_audit(200) if x["action"] == "config.update"]
    assert rows
    assert "api_key" not in (rows[0]["after"] or "")
    assert "bootstrap_password" not in (rows[0]["after"] or "")


def test_denied_access_is_audited(anon_client):
    anon_client.get("/api/config")
    from app.auth.deps import auth_store

    rows = [x for x in auth_store().recent_audit(200) if x["action"] == "access.denied"]
    assert rows
```

### Step 3: 跑

```bash
$PY -m pytest tests/test_audit.py tests/test_auth_api.py -q
```
Expected: 全绿

---

## Task 6: 前端登录与守卫

**Files:**
- Modify: `web/src/api.js`
- Create: `web/src/views/Login.vue`
- Modify: `web/src/main.js`
- Modify: `web/src/App.vue`

### Step 1: api.js

只改 `req` 与 `openStream`，**不要整文件替换**（会删掉 `api/monitor/openStream/STATUS/...` 全部导出）：

```js
export class AuthError extends Error {}

async function req(path, options = {}) {
  const res = await fetch(BASE + path, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    ...options
  })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = body.detail || JSON.stringify(body)
    } catch (e) { /* ignore */ }
    if (res.status === 401 && path !== '/auth/login') {
      if (location.pathname !== '/admin/login') location.href = '/admin/login'
      throw new AuthError(detail)
    }
    throw new Error(`${res.status} ${detail}`)
  }
  return res.json()
}
```

`openStream` 的 `new EventSource(BASE + path)` 改为：

```js
  const es = new EventSource(BASE + path, { withCredentials: true })
```

并在 `api` 对象中追加：

```js
  auth: {
    login: (username, password) => req('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password })
    }),
    logout: () => req('/auth/logout', { method: 'POST' }),
    me: () => req('/auth/me')
  },
```

### Step 2: Login.vue

```vue
<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'

const router = useRouter()
const username = ref('admin')
const password = ref('')
const error = ref('')
const loading = ref(false)

async function submit() {
  error.value = ''
  loading.value = true
  try {
    await api.auth.login(username.value, password.value)
    router.replace('/admin/dashboard')
  } catch (e) {
    error.value = e.message || '登录失败'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-wrap">
    <form class="login-card" @submit.prevent="submit">
      <h1>民法典智能问答</h1>
      <div class="login-sub">ADMIN CONSOLE</div>
      <label>
        <span>用户名</span>
        <input v-model="username" autocomplete="username" />
      </label>
      <label>
        <span>密码</span>
        <input v-model="password" type="password" autocomplete="current-password" />
      </label>
      <div v-if="error" class="login-error">{{ error }}</div>
      <button :disabled="loading">{{ loading ? '登录中…' : '登录' }}</button>
      <router-link class="login-back" to="/">← 返回问答页</router-link>
    </form>
  </div>
</template>

<style scoped>
.login-wrap { min-height: 100vh; display: grid; place-items: center; background: var(--bg); }
.login-card { width: 320px; display: flex; flex-direction: column; gap: 14px;
  padding: 28px; border: 1px solid var(--line); border-radius: 12px; background: var(--panel); }
.login-card h1 { font-size: 18px; margin: 0; }
.login-sub { font-size: 11px; letter-spacing: .12em; color: var(--muted); }
label { display: flex; flex-direction: column; gap: 6px; font-size: 12px; color: var(--muted); }
input { padding: 8px 10px; border: 1px solid var(--line); border-radius: 6px;
  background: var(--bg); color: var(--text); }
button { padding: 9px; border: 0; border-radius: 6px; background: var(--accent); color: #fff; cursor: pointer; }
button:disabled { opacity: .6; cursor: default; }
.login-error { color: var(--bad); font-size: 12px; }
.login-back { font-size: 12px; color: var(--muted); text-align: center; }
</style>
```

### Step 3: main.js

```js
import Login from './views/Login.vue'
```

`routes` 数组在 `{ path: '/admin', redirect: '/admin/dashboard' }` 之前插入：

```js
    { path: '/admin/login', component: Login, meta: { layout: 'blank', title: '登录' } },
```

**不新增路由守卫**：Cookie 是 HttpOnly，JS 读不到登录态；是否登录由后端 401 触发 `req` 跳转 `/admin/login` 决定。加一个只 `return true` 的守卫只会制造「已鉴权」的错觉。

### Step 4: App.vue

`isUser` 改为同时覆盖 `blank`：

```js
const bare = computed(() => ['user', 'blank'].includes(route.meta.layout))
```

模板第一行 `v-if="isUser"` 改为 `v-if="bare"`，其余不变。

侧栏底部加登出：

```vue
        <div style="margin-top: 8px">
          <a href="#" @click.prevent="logout">退出登录</a>
        </div>
```

```js
async function logout() {
  try { await api.auth.logout() } catch (e) { /* ignore */ }
  location.href = '/admin/login'
}
```

### Step 5: 构建

```bash
python scripts/build_web.py
```
Expected: 输出构建成功，`web/dist/index.html` 更新时间戳变化，无 esbuild 报错

---

## Task 7: 全量回归

**Files:** 无新增

### Step 1: 全量测试

```bash
$PY -m pytest -q
```
Expected: 全绿（新增约 30 条，原有 1300+ 条不得回退）

### Step 2: 手工冒烟

```bash
$PY -m app.cli serve
```

另开终端：

```bash
curl -i http://127.0.0.1:8000/api/stats                       # 401
curl -i http://127.0.0.1:8000/api/health                      # 200
curl -i -c /tmp/c.txt -X POST http://127.0.0.1:8000/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<bootstrap_admin.txt 中的密码>"}'   # 200
curl -i -b /tmp/c.txt http://127.0.0.1:8000/api/stats         # 200
```

浏览器验收：
1. 匿名打开 `/`，提问「房东不退押金怎么办」→ 正常流式作答，引用可点开。
2. 新开无痕窗口，带上刚才的 `session_id` 访问 `/api/chat/session` → 404。
3. 访问 `/admin/dashboard` → 跳 `/admin/login`；登录后各页正常。
4. 问答中输入「我手机号13800138000，押金能要回来吗」→ 管理端会话记录里该句显示 `[手机号]`。

### Step 3: 文档

`README.md` 增补「身份与安全」一节：

```markdown
## 身份与安全

- 匿名用户：可直接问答，会话按浏览器 Cookie 隔离，换浏览器看不到别人的会话。
- 管理员：`/admin/login` 登录后进入管理控制台；初始凭证在 `data/bootstrap_admin.txt`（或由 `CIVIL_QA_ADMIN_PASSWORD` 指定）。
- PII：手机号/身份证/银行卡/邮箱在入模前脱敏，落库存脱敏文本。
- 关闭鉴权（仅单机演示）：`CIVIL_QA_AUTH=0`。
```

---

## 验收清单

| 项 | 通过标准 |
|---|---|
| 单元测试 | `pytest -q` 全绿，新增用例覆盖 PII / AuthStore / 鉴权 / 越权 / 审计 |
| 匿名可用 | 未登录可问答、可看条文详情，不可访问管理端点与监控端点 |
| 归属隔离 | 跨浏览器带他人 session_id → 404；会话列表只返回自己的 |
| 管理保护 | `/api/stats` `/api/config` `/api/monitor/*` 未登录 401；非 admin 角色 403 |
| 审计 | 配置变更、索引重载、登录成功/失败、越权拒绝均有记录；不含密钥 |
| PII | 入模与落库均无 11 位手机号、18 位身份证原文 |
| 前端 | `/admin/dashboard` 未登录跳登录页；登录后全功能；构建脚本无报错 |
| 兼容 | 旧 `sessions.db`（4 列、16 行）可读写；历史会话仅管理员可见 |

---

## 不在本批范围（P1，第二批）

限流/日配额、成本核算、LLM 熔断、反馈闭环、质量看板、评测门禁、`/api/monitor/cost`、`/api/feedback/export`。
本批完成后，原 2527 行计划中的 Task 6/7 需按本批的 `owner_id` 与 `runtime` 结构重写后再执行。
