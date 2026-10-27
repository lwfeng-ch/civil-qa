# 企业级业务基座 实施计划（P0 + P1）

> **For agentic workers:** 按 Task 顺序执行，每个 Task 完成即跑测试并提交。禁止跳步、禁止 `git add -A`。
> 关联规格：`docs/specs/2026-10-21-enterprise-baseline.md`

**Goal:** 给现有问答系统补上身份、归属、审计、配额、成本、降级、反馈七项业务能力，算法层零改动。

**Architecture:** 新增 `app/auth`（身份与会话）、`app/security`（PII/审计）、`app/guard`（限流/熔断/成本）、`app/api/{auth,chat,quality,public}.py` 四个模块；`admin.py` 只保留管理端点并整体挂 `require_admin`；`runtime.py` 承载共享单例。前端加登录页与路由守卫。

**Tech Stack:** FastAPI · SQLite · 标准库（hashlib.scrypt / secrets / hmac）· Vue 3 + Vite。**不新增依赖。**

---

## 执行前必读

1. 工作区有并行会话的未提交改动。**每一步只 `git add` 本任务列出的文件**，绝不 `git add -A`、绝不 `git checkout --`。
2. 不得修改 `app/loop/`、`app/verify/`、`app/retrieval/` 的内部实现。
3. `app/api/monitor.py`、`app/observe/` 归其他会话维护，只允许在 `server.py` 挂载时加参数，不改其内部。
4. 所有测试必须在 `CIVIL_QA_OFFLINE=1` 下通过，不得出网。
5. 提交信息用 `feat(guard): ...` / `feat(auth): ...` 前缀，一任务一提交。

**统一命令**

```bash
cd /d/work/毕设
PY="D:/ProgramData/anaconda3/envs/civil-qa/python.exe"
$PY -m pytest -q
```

---

## Task 1: 配置骨架 + PII 脱敏

**Files:**
- Modify: `app/config.py`
- Create: `app/security/__init__.py`
- Create: `app/security/pii.py`
- Modify: `config.yaml`
- Test: `tests/test_pii.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_pii.py
from app.security.pii import mask


def test_mask_phone_and_id_card():
    text, types = mask("我叫张三，手机13800138000，身份证110101199001011234")
    assert "13800138000" not in text
    assert "110101199001011234" not in text
    assert "[手机号]" in text
    assert "[身份证号]" in text
    assert types == ["身份证号", "手机号"]


def test_mask_bank_card_not_split_by_phone_rule():
    text, types = mask("卡号 6222021234567890123 转给他")
    assert "6222021234567890123" not in text
    assert types == ["银行卡号"]


def test_mask_email():
    text, types = mask("发到 lawyer@example.com 就行")
    assert "lawyer@example.com" not in text
    assert types == ["邮箱"]


def test_mask_keeps_legal_text():
    text, types = mask("《民法典》第五百七十七条规定，违约方应当承担继续履行责任。")
    assert text == "《民法典》第五百七十七条规定，违约方应当承担继续履行责任。"
    assert types == []


def test_mask_no_digits_boundary_false_positive():
    # 18 位身份证规则的边界：20 位数字不应被当成身份证
    text, _ = mask("订单号 12345678901234567890")
    assert "12345678901234567890" in text
```

- [ ] **Step 2: 跑测试确认失败**

Run: `$PY -m pytest tests/test_pii.py -q`
Expected: `ModuleNotFoundError: No module named 'app.security'`

- [ ] **Step 3: 实现**

`app/security/__init__.py` 留空。

`app/security/pii.py`：

```python
"""PII 脱敏：只处理格式确定的标识符。

为什么不做姓名：正则识别姓名的误杀率不可接受（「本人」「法人」「相对人」都是法律术语），
姓名处理放在提示词层（要求模型不复述当事人身份），代码层不猜。
"""
from __future__ import annotations

import re

# 顺序即优先级：长模式在前，避免 18 位身份证被 11 位手机号规则切碎
_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("身份证号", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("银行卡号", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    ("手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("邮箱", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
]


def mask(text: str) -> tuple[str, list[str]]:
    """返回 (脱敏文本, 命中类型列表)。类型列表不含原值，可直接进审计。"""
    if not text:
        return "", []
    hits: list[str] = []
    out = text
    for name, pattern in _RULES:
        if pattern.search(out) is None:
            continue
        hits.append(name)
        out = pattern.sub(f"[{name}]", out)
    return out, hits
```

- [ ] **Step 4: 配置新增四段**

在 `app/config.py` 的 `ObservabilityConfig` 之后加：

```python
@dataclass
class AuthConfig:
    db_path: str = "data/auth.db"
    bootstrap_user: str = "admin"
    bootstrap_password: str = ""
    session_ttl_s: int = 28800       # 8 小时
    cookie_secure: bool = False      # 生产 HTTPS 下置 true


@dataclass
class GuardConfig:
    enabled: bool = True
    rpm: int = 12                    # 每 owner 每分钟请求数
    burst: int = 4                   # 令牌桶容量
    daily_requests: int = 200
    daily_tokens: int = 2_000_000
    max_concurrency: int = 4
    breaker_failures: int = 5
    breaker_cooldown_s: float = 60.0


@dataclass
class PricingConfig:
    input_per_1k: float = 0.0        # 元/千 token，0 表示不计价
    output_per_1k: float = 0.0
    currency: str = "CNY"


@dataclass
class SecurityConfig:
    mask_pii: bool = True
    store_masked: bool = True
```

`Config` 增加字段：

```python
    auth: AuthConfig = field(default_factory=AuthConfig)
    guard: GuardConfig = field(default_factory=GuardConfig)
    pricing: PricingConfig = field(default_factory=PricingConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
```

在 `load_config` 末尾（`return cfg` 之前）加环境变量覆盖：

```python
    cfg.auth.db_path = os.getenv("CIVIL_QA_AUTH_DB", cfg.auth.db_path)
    if os.getenv("CIVIL_QA_ADMIN_USER"):
        cfg.auth.bootstrap_user = os.environ["CIVIL_QA_ADMIN_USER"]
    if os.getenv("CIVIL_QA_ADMIN_PASSWORD"):
        cfg.auth.bootstrap_password = os.environ["CIVIL_QA_ADMIN_PASSWORD"]
    guard_env = os.getenv("CIVIL_QA_GUARD")
    if guard_env is not None:
        cfg.guard.enabled = guard_env.strip().lower() in {"1", "true", "yes", "on"}
```

`config.yaml` 末尾追加：

```yaml
auth:
  db_path: data/auth.db
  bootstrap_user: admin
  bootstrap_password: ""      # 留空则首启随机生成，写入 data/bootstrap_admin.txt
  session_ttl_s: 28800
  cookie_secure: false

guard:
  enabled: true
  rpm: 12
  burst: 4
  daily_requests: 200
  daily_tokens: 2000000
  max_concurrency: 4
  breaker_failures: 5
  breaker_cooldown_s: 60

pricing:
  input_per_1k: 0.0           # 元/千 token，填了才计价
  output_per_1k: 0.0
  currency: CNY

security:
  mask_pii: true
  store_masked: true
```

- [ ] **Step 5: 跑测试确认通过**

Run: `$PY -m pytest tests/test_pii.py -q`
Expected: `5 passed`

- [ ] **Step 6: 提交**

```bash
git add app/config.py app/security/__init__.py app/security/pii.py config.yaml tests/test_pii.py
git commit -m "feat(security): add config skeleton and PII masking"
```

---

## Task 2: AuthStore（用户 / 令牌 / 用量 / 审计）

**Files:**
- Create: `app/auth/__init__.py`
- Create: `app/auth/store.py`
- Test: `tests/test_auth_store.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_auth_store.py
import time

import pytest

from app.auth.store import AuthStore, hash_password, verify_password


@pytest.fixture()
def store(tmp_path):
    return AuthStore(tmp_path / "auth.db")


def test_password_hash_roundtrip():
    enc = hash_password("s3cret")
    assert enc.startswith("scrypt$")
    assert verify_password("s3cret", enc) is True
    assert verify_password("wrong", enc) is False


def test_bootstrap_creates_single_admin(store):
    store.ensure_bootstrap("admin", "pw123456")
    store.ensure_bootstrap("admin", "pw123456")
    assert store.count_users() == 1
    assert store.authenticate("admin", "pw123456")["username"] == "admin"
    assert store.authenticate("admin", "bad") is None


def test_session_resolve_and_revoke(store):
    store.ensure_bootstrap("admin", "pw123456")
    user = store.authenticate("admin", "pw123456")
    token, expires = store.create_session(user["id"], ip="127.0.0.1", user_agent="pytest")
    assert expires > time.time()
    assert store.resolve(token)["username"] == "admin"
    store.revoke(token)
    assert store.resolve(token) is None


def test_expired_session_rejected(store):
    store.ensure_bootstrap("admin", "pw123456")
    user = store.authenticate("admin", "pw123456")
    token, _ = store.create_session(user["id"], ip="", user_agent="", ttl_s=-1)
    assert store.resolve(token) is None


def test_usage_and_audit(store):
    store.bump_usage("a:abc", tokens=120)
    store.bump_usage("a:abc", tokens=80)
    req, tokens = store.usage("a:abc")
    assert (req, tokens) == (2, 200)

    store.audit(actor="u:1", role="admin", action="config.update",
                target="loop.max_turns", before={"v": 8}, after={"v": 6},
                ip="127.0.0.1", result="ok")
    rows = store.list_audit(limit=10)
    assert rows[0]["action"] == "config.update"
    assert rows[0]["before"] == {"v": 8}
```

- [ ] **Step 2: 跑测试确认失败**

Run: `$PY -m pytest tests/test_auth_store.py -q`
Expected: `ModuleNotFoundError: No module named 'app.auth'`

- [ ] **Step 3: 实现 `app/auth/store.py`**

```python
"""身份存储：用户、管理会话、日用量、审计。

设计说明：
  - 管理令牌用 opaque + 数据库会话，不用 JWT：本系统只有一个后端消费令牌，
    且需要「登出即失效、禁用即失效」的可撤销性，JWT 还得再引入黑名单。
  - 密码用 hashlib.scrypt（标准库），不新增 passlib/argon2 依赖。
  - 审计写失败只告警，绝不影响主请求。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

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
CREATE TABLE IF NOT EXISTS usage_daily (
  owner_id TEXT NOT NULL,
  day TEXT NOT NULL,
  requests INTEGER NOT NULL DEFAULT 0,
  tokens INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL,
  PRIMARY KEY (owner_id, day)
);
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

SCRYPT_N, SCRYPT_R, SCRYPT_P = 16384, 8, 1


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                        n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, n, r, p, salt_b64, hash_b64 = encoded.split("$")
        if algo != "scrypt":
            return False
        expected = _unb64(hash_b64)
        dk = hashlib.scrypt(password.encode("utf-8"), salt=_unb64(salt_b64),
                            n=int(n), r=int(r), p=int(p), dklen=len(expected))
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    # ---------------- 用户 ----------------

    def count_users(self) -> int:
        with self._conn() as conn:
            return int(conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"])

    def ensure_bootstrap(self, username: str, password: str) -> None:
        """首个管理员只创建一次；已有用户则直接返回。"""
        if self.count_users() > 0:
            return
        self.create_user(username, password)

    def create_user(self, username: str, password: str, role: str = "admin") -> int:
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO users(username, password_hash, role, created_at) VALUES (?,?,?,?)",
                (username, hash_password(password), role, time.time()),
            )
            return int(cur.lastrowid)

    def authenticate(self, username: str, password: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if row is None or row["disabled"]:
                return None
            if not verify_password(password, row["password_hash"]):
                return None
            conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (time.time(), row["id"]))
            return {"id": row["id"], "username": row["username"], "role": row["role"]}

    # ---------------- 管理会话 ----------------

    def create_session(self, user_id: int, ip: str = "", user_agent: str = "",
                       ttl_s: int = 28800) -> tuple[str, float]:
        token = secrets.token_urlsafe(32)
        now = time.time()
        expires = now + float(ttl_s)
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO admin_sessions(token_hash, user_id, created_at, expires_at,
                                             last_seen_at, ip, user_agent)
                   VALUES (?,?,?,?,?,?,?)""",
                (_token_hash(token), user_id, now, expires, now, ip, user_agent[:200]),
            )
        return token, expires

    def resolve(self, token: str) -> dict | None:
        if not token:
            return None
        now = time.time()
        with self._conn() as conn:
            row = conn.execute(
                """SELECT s.token_hash, s.expires_at, u.id, u.username, u.role, u.disabled
                   FROM admin_sessions s JOIN users u ON u.id = s.user_id
                   WHERE s.token_hash=?""",
                (_token_hash(token),),
            ).fetchone()
            if row is None or row["expires_at"] <= now or row["disabled"]:
                return None
            conn.execute("UPDATE admin_sessions SET last_seen_at=? WHERE token_hash=?",
                         (now, row["token_hash"]))
            return {"id": row["id"], "username": row["username"], "role": row["role"]}

    def revoke(self, token: str) -> None:
        if not token:
            return
        with self._conn() as conn:
            conn.execute("DELETE FROM admin_sessions WHERE token_hash=?", (_token_hash(token),))

    def prune_sessions(self) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM admin_sessions WHERE expires_at < ?", (time.time(),))

    # ---------------- 用量 ----------------

    def bump_usage(self, owner_id: str, tokens: int = 0) -> None:
        day = time.strftime("%Y-%m-%d")
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO usage_daily(owner_id, day, requests, tokens, updated_at)
                   VALUES (?,?,1,?,?)
                   ON CONFLICT(owner_id, day) DO UPDATE SET
                     requests = requests + 1,
                     tokens = tokens + excluded.tokens,
                     updated_at = excluded.updated_at""",
                (owner_id, day, max(0, int(tokens)), now),
            )

    def usage(self, owner_id: str, day: str | None = None) -> tuple[int, int]:
        day = day or time.strftime("%Y-%m-%d")
        with self._conn() as conn:
            row = conn.execute(
                "SELECT requests, tokens FROM usage_daily WHERE owner_id=? AND day=?",
                (owner_id, day),
            ).fetchone()
        return (int(row["requests"]), int(row["tokens"])) if row else (0, 0)

    def usage_range(self, days: int = 7) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT owner_id, day, requests, tokens FROM usage_daily
                   ORDER BY day DESC, requests DESC LIMIT ?""",
                (max(1, int(days)) * 200,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------------- 审计 ----------------

    def audit(self, actor: str, role: str, action: str, target: str = "",
              before: Any = None, after: Any = None, ip: str = "", result: str = "ok") -> None:
        try:
            with self._conn() as conn:
                conn.execute(
                    """INSERT INTO audit_log(ts, actor, role, action, target, before, after, ip, result)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (time.time(), actor, role, action, target,
                     json.dumps(before, ensure_ascii=False) if before is not None else None,
                     json.dumps(after, ensure_ascii=False) if after is not None else None,
                     ip, result),
                )
        except Exception as e:  # noqa: BLE001
            log.warning("审计写入失败（不影响主流程）：%s", e)

    def list_audit(self, limit: int = 100, action: str = "") -> list[dict]:
        sql = "SELECT * FROM audit_log"
        params: list[Any] = []
        if action:
            sql += " WHERE action=?"
            params.append(action)
        sql += " ORDER BY ts DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for key in ("before", "after"):
                d[key] = json.loads(d[key]) if d[key] else None
            out.append(d)
        return out
```

- [ ] **Step 4: 跑测试确认通过**

Run: `$PY -m pytest tests/test_auth_store.py -q`
Expected: `5 passed`

- [ ] **Step 5: 提交**

```bash
git add app/auth/__init__.py app/auth/store.py tests/test_auth_store.py
git commit -m "feat(auth): add auth store with scrypt password and opaque sessions"
```

---

## Task 3: 运行时抽离 + 匿名身份 + 登录 API + 路由拆分

**Files:**
- Create: `app/api/runtime.py`
- Create: `app/auth/deps.py`
- Create: `app/api/auth.py`
- Create: `app/api/public.py`
- Create: `app/api/chat.py`
- Modify: `app/api/admin.py`（删 chat 段、改 import、router 加依赖）
- Modify: `app/api/server.py`
- Modify: `tests/conftest.py`
- Modify: `tests/test_api.py`
- Test: `tests/test_auth_api.py`

- [ ] **Step 1: 建 `app/api/runtime.py`，把 admin.py 的共享状态搬过来**

```python
"""API 运行时单例：配置、检索器、引擎工厂、会话存储。

admin.py 与 chat.py 必须共享同一份实例，否则会出现
「管理台改了阈值，用户端仍用旧配置」的双缓存问题。
"""
from __future__ import annotations

import copy
import os
import threading
from pathlib import Path
from typing import Any

from ..chat.store import ChatStore
from ..config import Config, load_config
from ..loop.driver import FakeDriver, build_driver
from ..loop.engine import Engine
from ..retrieval.hybrid import Retriever

ROOT = Path(__file__).resolve().parent.parent.parent

_state: dict[str, Any] = {"cfg": load_config(), "retriever": None}
# 只保护检索器懒加载。原来用一把全局锁串行化所有问答，多用户会互相饿死；
# Retriever 的搜索路径是只读的，_vector_down/_rerank_down 是幂等置位，可以并发。
_retriever_lock = threading.RLock()

_sessions_path = Path(os.getenv("CIVIL_QA_SESSIONS_DB") or ROOT / "data" / "sessions.db")
STORE = ChatStore(_sessions_path)


def cfg() -> Config:
    return _state["cfg"]


def retriever() -> Retriever:
    if _state["retriever"] is None:
        with _retriever_lock:
            if _state["retriever"] is None:
                _state["retriever"] = Retriever(cfg())
    return _state["retriever"]


def reset_retriever() -> None:
    _state["retriever"] = None


def make_engine(mode: str | None = None, overrides: dict | None = None) -> Engine:
    cfg_ = copy.deepcopy(cfg())
    if overrides:
        for k, v in overrides.items():
            section, _, field = k.partition(".")
            if field and hasattr(cfg_, section):
                setattr(getattr(cfg_, section), field, v)
    if mode and mode != "auto":
        cfg_.llm.provider = "fake"
        cfg_.llm.fake_mode = mode  # type: ignore[attr-defined]
        driver = FakeDriver(mode=mode)
    else:
        driver = build_driver(cfg_)
    return Engine(cfg_, retriever=retriever(), driver=driver)
```

- [ ] **Step 2: 改 `admin.py`**

删除文件中的：`import copy`（若不再用）、`_state`、`_lock`、`_store`、`_cfg`、`_retriever`、`_reset_retriever`、`_make_engine`、`ChatReq`、`_resolve_session`、`chat`、`chat_stream`、`chat_session`、`chat_sessions`、`AskReq/ask/ask_stream` 中属于用户端流式的部分保持（`/api/ask` 是测试台，留在 admin）。

替换头部 import：

```python
from .runtime import ROOT, STORE as _store, cfg as _cfg, make_engine as _make_engine
from .runtime import reset_retriever as _reset_retriever, retriever as _retriever
from .deps import require_admin
```

`router` 改为：

```python
router = APIRouter(prefix="/api", tags=["admin"], dependencies=[Depends(require_admin)])
```

`with _lock:` 在 admin.py 中共有 5 处（`ask`、`ask_stream`、`chat`、`chat_stream`、`eval_run`；后两处在 Step 3 会随 chat 段删除）。本任务统一改为直接调用（并发闸门在 Task 6 加）：

```python
    res = _make_engine(req.mode, req.overrides).run(req.question)
```

> 逐个检查：`grep -n "with _lock" app/api/admin.py`，Task 3 结束时该命令必须无输出（chat 段已迁走，剩余三处已改）。

`_store.create(title=question)` 改成 `_store.create(title=question)`（签名在 Task 4 才加 owner，这里不动）。

把 `health()` 整个函数剪切到 `app/api/public.py`：

```python
"""公开端点：探活与前端首屏需要的最少信息，不要求登录。"""
from __future__ import annotations

from fastapi import APIRouter

from .runtime import cfg as _cfg, retriever as _retriever

router = APIRouter(prefix="/api", tags=["public"])


@router.get("/health")
def health() -> dict:
    cfg = _cfg()
    return {
        "ok": True,
        "index_exists": cfg.index_path.exists(),
        "provider": cfg.llm.provider,
        "model": cfg.llm.model,
        "articles": len(_retriever().articles) if cfg.index_path.exists() else 0,
    }
```

- [ ] **Step 3: 建 `app/api/chat.py`（先迁出，归属校验在 Task 4）**

```python
"""用户端多轮问答：匿名可用，会话按 owner 隔离（Task 4 接入）。"""
from __future__ import annotations

import json
import queue
import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..auth.deps import require_owner
from .runtime import STORE as _store, cfg as _cfg, make_engine as _make_engine

router = APIRouter(prefix="/api/chat", tags=["chat"])

_EVENTS = {"intent", "decision", "search", "evidence_delta", "verify", "gate_triggered", "blocked"}


class ChatReq(BaseModel):
    question: str
    session_id: str | None = None
    mode: str = "auto"


def _resolve_session(sid: str | None, question: str, owner_id: str) -> str:
    if sid and _store.exists(sid):
        return sid
    return _store.create(title=question)


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


@router.post("")
def chat(req: ChatReq, owner_id: str = Depends(require_owner)) -> dict:
    sid = _resolve_session(req.session_id, req.question, owner_id)
    history = _store.history(sid, max_turns=5)
    _store.append(sid, "user", req.question)
    res = _make_engine(req.mode).run(req.question, session_id=sid, history=history)
    message_id = _store.append(
        sid, "assistant", res.answer,
        [c.to_dict() for c in res.citations],
        {"status": res.status, "rounds": res.rounds, "tokens": res.tokens,
         "checks": res.checks, "trace_id": res.trace_id},
    )
    return {"session_id": sid, "message_id": message_id, "result": res.to_dict()}


@router.get("/stream")
def chat_stream(question: str, session_id: str = "", mode: str = "auto",
                owner_id: str = Depends(require_owner)) -> StreamingResponse:
    sid = _resolve_session(session_id or None, question, owner_id)
    history = _store.history(sid, max_turns=5)
    _store.append(sid, "user", question)

    def gen():
        q: queue.Queue = queue.Queue()

        def sink(rec: dict) -> None:
            if rec.get("event") in _EVENTS:
                q.put({"type": "event", "event": rec.get("event"), "data": rec})

        def work() -> None:
            try:
                res = _make_engine(mode).run(question, session_id=sid, history=history, on_event=sink)
                message_id = _store.append(
                    sid, "assistant", res.answer,
                    [c.to_dict() for c in res.citations],
                    {"status": res.status, "rounds": res.rounds, "tokens": res.tokens,
                     "checks": res.checks, "trace_id": res.trace_id},
                )
                q.put({"type": "result", "data": {**res.to_dict(), "session_id": sid,
                                                  "message_id": message_id}})
            except Exception as e:  # noqa: BLE001
                q.put({"type": "error", "message": str(e)})
            finally:
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        yield _sse({"type": "start", "session_id": sid})
        while True:
            try:
                item = q.get(timeout=15)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if item is None:
                break
            yield _sse(item)
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/session")
def chat_session(session_id: str, owner_id: str = Depends(require_owner)) -> dict:
    if not _store.exists(session_id):
        raise HTTPException(404, "会话不存在")
    return {"session_id": session_id, "messages": _store.messages(session_id)}


@router.get("/sessions")
def chat_sessions(limit: int = 30, owner_id: str = Depends(require_owner)) -> dict:
    return {"sessions": _store.recent(limit)}
```

> 注意：前端路径从 `/api/chat` 变为 `/api/chat`（POST）与 `/api/chat/stream`，与原来一致（原来是 `/api/chat` 和 `/api/chat/stream`），无需改前端路径。

- [ ] **Step 4: 建 `app/auth/deps.py`**

```python
"""身份依赖：从 request.state 取中间件解析好的 owner / admin。"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request

from ..config import Config, load_config
from .store import AuthStore

OWNER_COOKIE = "civilqa_owner"
ADMIN_COOKIE = "civilqa_admin"
OWNER_MAX_AGE = 31536000

_store: AuthStore | None = None
_lock = threading.Lock()
_login_fails: dict[str, list[float]] = {}


def auth_store() -> AuthStore:
    """惰性单例：首次调用时才建库并 bootstrap，避免 import 期写盘。"""
    global _store
    if _store is not None:
        return _store
    with _lock:
        if _store is not None:
            return _store
        cfg = load_config()
        path = Path(os.getenv("CIVIL_QA_AUTH_DB") or cfg.auth.db_path)
        if not path.is_absolute():
            from ..api.runtime import ROOT
            path = ROOT / path
        store = AuthStore(path)
        user = os.getenv("CIVIL_QA_ADMIN_USER") or cfg.auth.bootstrap_user or "admin"
        pwd = os.getenv("CIVIL_QA_ADMIN_PASSWORD") or cfg.auth.bootstrap_password
        generated = not pwd
        if generated:
            import secrets
            pwd = secrets.token_urlsafe(12)
        store.ensure_bootstrap(user, pwd)
        if generated and store.count_users() == 1:
            out = path.parent / "bootstrap_admin.txt"
            out.write_text(f"{user}\n{pwd}\n", encoding="utf-8")
            print(f"[auth] 已生成管理员初始凭证：{user} / {pwd}（同时写入 {out}）", flush=True)
        _store = store
        return _store


def reset_auth_store() -> None:
    """仅测试使用：切换 CIVIL_QA_AUTH_DB 后重建单例。"""
    global _store
    with _lock:
        _store = None


def require_owner(request: Request) -> str:
    owner = getattr(request.state, "owner_id", "")
    if not owner:
        raise HTTPException(401, "身份未初始化")
    return owner


def require_admin(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user:
        _record_denied(request)
        raise HTTPException(401, "未登录或登录已过期", headers={"WWW-Authenticate": "Cookie"})
    return user


def _record_denied(request: Request) -> None:
    """同一 IP + 路径 60 秒只记一条，防止扫描把审计表刷爆。"""
    key = f"{request.client.host if request.client else '-'}:{request.url.path}"
    now = time.time()
    hits = _login_fails.setdefault(key, [])
    if hits and now - hits[-1] < 60:
        return
    hits.append(now)
    auth_store().audit(
        actor="anon", role="anon", action="access.denied",
        target=request.url.path, ip=key.split(":")[0], result="denied",
    )


def login_throttle(ip: str, limit: int = 5, window_s: float = 300.0) -> None:
    """登录失败限流：超限抛 429。成功登录时调用 clear_login_fails。"""
    now = time.time()
    hits = [t for t in _login_fails.get(f"login:{ip}", []) if now - t < window_s]
    _login_fails[f"login:{ip}"] = hits
    if len(hits) >= limit:
        raise HTTPException(429, "尝试次数过多，请稍后再试",
                            headers={"Retry-After": str(int(window_s))})


def record_login_fail(ip: str) -> None:
    _login_fails.setdefault(f"login:{ip}", []).append(time.time())


def clear_login_fails(ip: str) -> None:
    _login_fails.pop(f"login:{ip}", None)
```

- [ ] **Step 5: 建 `app/api/auth.py`**

```python
"""管理端登录：opaque token + HttpOnly Cookie。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from ..auth.deps import (ADMIN_COOKIE, auth_store, clear_login_fails, login_throttle,
                         record_login_fail, require_admin)
from ..config import load_config

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginReq(BaseModel):
    username: str
    password: str


def _ip(request: Request) -> str:
    return request.client.host if request.client else "-"


@router.post("/login")
def login(body: LoginReq, request: Request, response: Response) -> dict:
    ip = _ip(request)
    login_throttle(ip)
    store = auth_store()
    user = store.authenticate(body.username, body.password)
    if user is None:
        record_login_fail(ip)
        store.audit(actor="anon", role="anon", action="auth.login.failed",
                    target=body.username, ip=ip, result="denied")
        raise HTTPException(401, "用户名或密码错误")

    ttl = load_config().auth.session_ttl_s
    token, expires = store.create_session(
        user["id"], ip=ip, user_agent=request.headers.get("user-agent", ""), ttl_s=ttl
    )
    clear_login_fails(ip)
    store.audit(actor=f"u:{user['id']}", role=user["role"], action="auth.login.success",
                target=user["username"], ip=ip, result="ok")
    response.set_cookie(
        ADMIN_COOKIE, token, max_age=ttl, httponly=True, samesite="lax", path="/",
        secure=load_config().auth.cookie_secure,
    )
    return {"user": user, "expires_at": expires}


@router.post("/logout")
def logout(request: Request, response: Response, user: dict = Depends(require_admin)) -> dict:
    token = request.cookies.get(ADMIN_COOKIE, "")
    auth_store().revoke(token)
    auth_store().audit(actor=f"u:{user['id']}", role=user["role"], action="auth.logout",
                       ip=_ip(request), result="ok")
    response.delete_cookie(ADMIN_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: dict = Depends(require_admin)) -> dict:
    return {"user": user}
```

补 `from fastapi import Depends`。

- [ ] **Step 6: 改 `server.py`**

```python
import secrets

from fastapi import Depends

from .admin import router as admin_router
from .auth import router as auth_router
from .chat import router as chat_router
from .deps import ADMIN_COOKIE, OWNER_COOKIE, OWNER_MAX_AGE, auth_store, require_admin
from .monitor import router as monitor_router
from .public import router as public_router

app.include_router(public_router)
app.include_router(auth_router)
app.include_router(chat_router)
app.include_router(admin_router)
app.include_router(monitor_router, dependencies=[Depends(require_admin)])
```

在 `app = FastAPI(...)` 之后、include 之前插入中间件：

```python
@app.middleware("http")
async def identity_middleware(request, call_next):
    owner = request.cookies.get(OWNER_COOKIE, "")
    fresh = ""
    if not owner.startswith("a_"):
        owner = "a_" + secrets.token_hex(16)
        fresh = owner
    request.state.owner_id = owner
    request.state.user = None
    token = request.cookies.get(ADMIN_COOKIE)
    if token:
        user = auth_store().resolve(token)
        if user is not None:
            request.state.user = user
            request.state.owner_id = f"u:{user['id']}"
    response = await call_next(request)
    if fresh:
        response.set_cookie(
            OWNER_COOKIE, fresh, max_age=OWNER_MAX_AGE, httponly=True,
            samesite="lax", path="/", secure=False,
        )
    return response
```

同时把 SPA 兜底路由排除 `/api/`（已有）保持不动。

- [ ] **Step 7: 改测试基座**

`tests/conftest.py` 追加：

```python
import shutil

_TMP = ROOT / "tests" / "_tmp"
os.environ.setdefault("CIVIL_QA_AUTH_DB", str(_TMP / "auth.db"))
os.environ.setdefault("CIVIL_QA_SESSIONS_DB", str(_TMP / "sessions.db"))
os.environ.setdefault("CIVIL_QA_ADMIN_PASSWORD", "test-admin-pass")
# 关键：强制 fake provider。现有 test_api 不测 /api/chat，所以历史测试从不出网；
# 新增的会话/反馈用例会真正跑 Engine，不切 fake 会打到 NVIDIA 端点。
os.environ.setdefault("CIVIL_QA_PROVIDER", "fake")
# 测试默认关掉限流：多用例共享进程，rpm=12 会互相踩。
# 限流逻辑本身由 tests/test_guard.py 直接构造 Limiter 覆盖，不依赖 API 级限流。
os.environ.setdefault("CIVIL_QA_GUARD", "0")


def pytest_sessionstart(session):
    shutil.rmtree(_TMP, ignore_errors=True)
    _TMP.mkdir(parents=True, exist_ok=True)
```

`tests/test_api.py` 的 fixture 改为：

```python
@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        r = c.post("/api/auth/login",
                   json={"username": "admin", "password": "test-admin-pass"})
        assert r.status_code == 200, r.text
        yield c
```

新增 `tests/test_auth_api.py`：

```python
import pytest
from fastapi.testclient import TestClient

from app.api.server import app


@pytest.fixture()
def anon():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def admin():
    with TestClient(app) as c:
        assert c.post("/api/auth/login", json={"username": "admin",
                                               "password": "test-admin-pass"}).status_code == 200
        yield c


def test_health_is_public(anon):
    assert anon.get("/api/health").status_code == 200


def test_admin_endpoint_requires_login(anon):
    assert anon.get("/api/stats").status_code == 401
    assert anon.get("/api/config").status_code == 401


def test_login_then_access(admin):
    assert admin.get("/api/stats").status_code == 200


def test_login_wrong_password(anon):
    r = anon.post("/api/auth/login", json={"username": "admin", "password": "bad"})
    assert r.status_code == 401
    assert "用户名或密码错误" in r.json()["detail"]


def test_me_and_logout(admin):
    assert admin.get("/api/auth/me").json()["user"]["username"] == "admin"
    assert admin.post("/api/auth/logout").status_code == 200
    assert admin.get("/api/auth/me").status_code == 401


def test_chat_works_anonymously(anon):
    r = anon.post("/api/chat", json={"question": "你好"})
    assert r.status_code == 200
    assert r.json()["session_id"]
```

- [ ] **Step 8: 跑测试**

Run: `$PY -m pytest tests/test_api.py tests/test_auth_api.py -q`
Expected: 全绿。若 `test_api` 中 `/api/chat` 相关用例失败，说明 chat 迁移漏了字段，按 spec §5 FR-2 核对。

- [ ] **Step 9: 提交**

```bash
git add app/api/runtime.py app/api/public.py app/api/chat.py app/api/auth.py app/auth/deps.py app/api/admin.py app/api/server.py tests/conftest.py tests/test_api.py tests/test_auth_api.py
git commit -m "feat(auth): add identity middleware, login API and split public/chat routers"
```

---

## Task 4: 会话归属隔离

**Files:**
- Modify: `app/chat/store.py`
- Modify: `app/api/chat.py`
- Test: `tests/test_session_owner.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_session_owner.py
import pytest
from fastapi.testclient import TestClient

from app.api.server import app


def _client():
    return TestClient(app)


def test_cross_owner_session_is_404():
    a, b = _client(), _client()
    sid = a.post("/api/chat", json={"question": "定金和订金有什么区别？"}).json()["session_id"]
    assert b.get("/api/chat/session", params={"session_id": sid}).status_code == 404
    assert a.get("/api/chat/session", params={"session_id": sid}).status_code == 200


def test_session_list_is_scoped():
    a, b = _client(), _client()
    a.post("/api/chat", json={"question": "你好"})
    assert len(b.get("/api/chat/sessions").json()["sessions"]) == 0
    assert len(a.get("/api/chat/sessions").json()["sessions"]) >= 1


def test_continue_foreign_session_creates_new_one():
    a, b = _client(), _client()
    sid_a = a.post("/api/chat", json={"question": "你好"}).json()["session_id"]
    sid_b = b.post("/api/chat", json={"question": "你好", "session_id": sid_a}).json()["session_id"]
    assert sid_b != sid_a
```

- [ ] **Step 2: 跑测试确认失败**

Run: `$PY -m pytest tests/test_session_owner.py -q`
Expected: `test_cross_owner_session_is_404` FAIL（返回 200）

- [ ] **Step 3: 改 `app/chat/store.py`**

SCHEMA 的 `sessions` 表加列（新库直接建，老库走迁移）：

```sql
CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    title      TEXT,
    owner_id   TEXT NOT NULL DEFAULT '',
    created_at REAL,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_sessions_owner ON sessions(owner_id, updated_at DESC);
```

`__init__` 里加迁移：

```python
    def _migrate(self, conn: sqlite3.Connection) -> None:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
        if "owner_id" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_owner ON sessions(owner_id, updated_at DESC)")
```

方法签名（保持向后兼容，`owner_id=None` 表示全量，供 monitor 使用）：

```python
    def create(self, title: str = "", owner_id: str = "") -> str:
        ...
        "INSERT INTO sessions(id, title, owner_id, created_at, updated_at) VALUES (?,?,?,?,?)",
        (sid, title[:60], owner_id, now, now),

    def owns(self, sid: str, owner_id: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT owner_id FROM sessions WHERE id=?", (sid,)
            ).fetchone()
        return row is not None and row["owner_id"] == owner_id

    def recent(self, limit: int = 30, owner_id: str | None = None) -> list[dict]:
        if owner_id is None:
            sql = """SELECT s.id, s.title, s.updated_at,
                            (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS n
                     FROM sessions s ORDER BY s.updated_at DESC LIMIT ?"""
            params: tuple = (limit,)
        else:
            sql = """SELECT s.id, s.title, s.updated_at,
                            (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS n
                     FROM sessions s WHERE s.owner_id=? ORDER BY s.updated_at DESC LIMIT ?"""
            params = (owner_id, limit)
        ...

    def append(...) -> int:
        ...
        return int(cur.lastrowid)
```

`append` 改为返回 `message_id`，原有调用方忽略返回值即可。

- [ ] **Step 4: 改 `app/api/chat.py`**

```python
def _resolve_session(sid: str | None, question: str, owner_id: str) -> str:
    if sid and _store.owns(sid, owner_id):
        return sid
    return _store.create(title=question, owner_id=owner_id)
```

`chat_session`：

```python
@router.get("/session")
def chat_session(session_id: str, owner_id: str = Depends(require_owner)) -> dict:
    if not _store.owns(session_id, owner_id):
        raise HTTPException(404, "会话不存在")
    return {"session_id": session_id, "messages": _store.messages(session_id)}
```

`chat_sessions`：

```python
    return {"sessions": _store.recent(limit, owner_id=owner_id)}
```

- [ ] **Step 5: 跑测试**

Run: `$PY -m pytest tests/test_session_owner.py tests/test_api.py -q`
Expected: 全绿

- [ ] **Step 6: 提交**

```bash
git add app/chat/store.py app/api/chat.py tests/test_session_owner.py
git commit -m "feat(chat): enforce session ownership on all session endpoints"
```

---

## Task 5: 审计埋点（配置变更 / 索引重载 / 反馈处理）

**Files:**
- Modify: `app/api/admin.py`
- Test: `tests/test_audit.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_audit.py
import pytest
from fastapi.testclient import TestClient

from app.api.server import app


@pytest.fixture()
def admin():
    with TestClient(app) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
        yield c


def test_config_change_is_audited(admin):
    r = admin.put("/api/config", json={"patch": {"loop.max_turns": 7}, "persist": False})
    assert r.status_code == 200
    rows = admin.get("/api/audit", params={"action": "config.update"}).json()["items"]
    assert rows, "配置变更必须留审计"
    assert rows[0]["before"] == {"loop.max_turns": 8}
    assert rows[0]["after"] == {"loop.max_turns": 7}
    assert "api_key" not in str(rows[0])


def test_denied_access_is_audited():
    with TestClient(app) as anon:
        assert anon.get("/api/config").status_code == 401
    with TestClient(app) as admin:
        admin.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
        rows = admin.get("/api/audit", params={"action": "access.denied"}).json()["items"]
    assert rows
```

- [ ] **Step 2: 跑测试确认失败**

Run: `$PY -m pytest tests/test_audit.py -q`
Expected: FAIL（404 `/api/audit`）

- [ ] **Step 3: 加审计接口与埋点**

`app/api/admin.py` 新增：

```python
@router.get("/audit")
def list_audit(limit: int = 100, action: str = "") -> dict:
    from ..auth.deps import auth_store
    items = auth_store().list_audit(limit=limit, action=action)
    return {"items": items, "count": len(items)}
```

`put_config` 改为：

```python
@router.put("/config")
def put_config(body: ConfigPatch, user: dict = Depends(require_admin)) -> dict:
    cfg = _cfg()
    applied = {}
    before = {}
    for key, value in body.patch.items():
        section, _, field = key.partition(".")
        if not field or section not in _PUBLIC_KEYS:
            continue
        target = getattr(cfg, section)
        if not hasattr(target, field):
            continue
        before[key] = getattr(target, field)
        setattr(target, field, value)
        applied[key] = value
    if body.persist:
        ...  # 原逻辑不动
    if any(k.startswith("retrieval.") for k in applied):
        _reset_retriever()
    from ..auth.deps import auth_store
    auth_store().audit(
        actor=f"u:{user['id']}", role=user["role"], action="config.update",
        target=",".join(applied) or "-", before=before, after=applied, result="ok",
    )
    return {"applied": applied, "persisted": body.persist}
```

`reload_index` 改为：

```python
@router.post("/reload")
def reload_index(user: dict = Depends(require_admin)) -> dict:
    _reset_retriever()
    from ..auth.deps import auth_store
    auth_store().audit(actor=f"u:{user['id']}", role=user["role"],
                       action="index.reload", result="ok")
    return {"ok": True, "articles": len(_retriever().articles)}
```

补 `from fastapi import Depends`。

- [ ] **Step 4: 跑测试**

Run: `$PY -m pytest tests/test_audit.py -q`
Expected: `2 passed`

- [ ] **Step 5: 提交**

```bash
git add app/api/admin.py tests/test_audit.py
git commit -m "feat(audit): audit config changes, index reload and denied access"
```

---

## Task 6: 限流 / 配额 / 熔断降级

**Files:**
- Create: `app/guard/__init__.py`
- Create: `app/guard/limits.py`
- Create: `app/guard/breaker.py`
- Create: `app/guard/cost.py`
- Modify: `app/api/runtime.py`
- Modify: `app/api/chat.py`
- Modify: `app/api/admin.py`
- Modify: `app/api/public.py`
- Test: `tests/test_guard.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_guard.py
import pytest

from app.guard.breaker import CircuitBreaker, ServiceDegraded
from app.guard.cost import estimate
from app.guard.limits import Limiter, RateLimited


def test_token_bucket_blocks_burst():
    lim = Limiter(rpm=60, burst=2, daily_requests=100, daily_tokens=10**9)
    assert lim.allow("a:1") is True
    assert lim.allow("a:1") is True
    assert lim.allow("a:1") is False


def test_bucket_is_per_owner():
    lim = Limiter(rpm=60, burst=1, daily_requests=100, daily_tokens=10**9)
    assert lim.allow("a:1") is True
    assert lim.allow("a:2") is True


def test_breaker_opens_after_threshold():
    b = CircuitBreaker(failures=2, cooldown_s=60)   # 冷却设长，避免断言瞬间就 half_open
    b.before(); b.record_failure()
    b.before(); b.record_failure()
    assert b.state == "open"
    with pytest.raises(ServiceDegraded):
        b.before()


def test_breaker_half_open_recovers():
    import time
    b = CircuitBreaker(failures=1, cooldown_s=0.01)
    b.record_failure()
    time.sleep(0.02)
    b.before()          # half_open 放一个探测
    b.record_success()
    assert b.state == "closed"
    b.before()          # 恢复后正常


def test_cost_estimate():
    assert estimate(1000, 0, input_per_1k=0.001, output_per_1k=0) == pytest.approx(0.001)
    assert estimate(0, 0, input_per_1k=0.001, output_per_1k=0.002) == 0
```

- [ ] **Step 2: 跑测试确认失败**

Run: `$PY -m pytest tests/test_guard.py -q`
Expected: `ModuleNotFoundError: No module named 'app.guard'`

- [ ] **Step 3: 实现 `app/guard/limits.py`**

```python
"""进程内限流。单实例实现，多实例部署时替换为 Redis（接口不变）。"""
from __future__ import annotations

import threading
import time


class RateLimited(RuntimeError):
    def __init__(self, scope: str, retry_after_s: int = 30, detail: str = "") -> None:
        super().__init__(detail or scope)
        self.scope = scope
        self.retry_after_s = retry_after_s
        self.detail = detail or "请求过于频繁，请稍后再试"


class _Bucket:
    __slots__ = ("tokens", "updated")

    def __init__(self, capacity: int) -> None:
        self.tokens = float(capacity)
        self.updated = time.time()


class Limiter:
    def __init__(self, rpm: int, burst: int, daily_requests: int, daily_tokens: int) -> None:
        self.rate_per_s = max(0.001, rpm / 60.0)
        self.capacity = max(1, burst)
        self.daily_requests = daily_requests
        self.daily_tokens = daily_tokens
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    def allow(self, owner_id: str, now: float | None = None) -> bool:
        now = now or time.time()
        with self._lock:
            b = self._buckets.get(owner_id)
            if b is None:
                b = _Bucket(self.capacity)
                self._buckets[owner_id] = b
            b.tokens = min(self.capacity, b.tokens + (now - b.updated) * self.rate_per_s)
            b.updated = now
            if b.tokens < 1.0:
                return False
            b.tokens -= 1.0
            return True

    def check_daily(self, owner_id: str, used_requests: int, used_tokens: int) -> None:
        if self.daily_requests > 0 and used_requests >= self.daily_requests:
            raise RateLimited("daily_requests", 3600, "今日问答次数已用完，请明天再试")
        if self.daily_tokens > 0 and used_tokens >= self.daily_tokens:
            raise RateLimited("daily_tokens", 3600, "今日 token 额度已用完，请明天再试")
```

- [ ] **Step 4: 实现 `app/guard/breaker.py`**

```python
"""LLM 熔断：连续失败后短路，冷却后半开探测。"""
from __future__ import annotations

import threading
import time


class ServiceDegraded(RuntimeError):
    """LLM 不可用时抛出，由 API 层转成带条文的降级回答。"""


class CircuitBreaker:
    def __init__(self, failures: int = 5, cooldown_s: float = 60.0) -> None:
        self.threshold = max(1, failures)
        self.cooldown_s = cooldown_s
        self._fails = 0
        self._state = "closed"
        self._opened_at = 0.0
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == "open" and time.time() - self._opened_at >= self.cooldown_s:
                self._state = "half_open"
            return self._state

    def before(self) -> None:
        with self._lock:
            if self._state == "open":
                if time.time() - self._opened_at < self.cooldown_s:
                    raise ServiceDegraded("LLM 服务暂时不可用（熔断中）")
                self._state = "half_open"

    def record_success(self) -> None:
        with self._lock:
            self._fails = 0
            self._state = "closed"

    def record_failure(self) -> None:
        with self._lock:
            self._fails += 1
            if self._state == "half_open" or self._fails >= self.threshold:
                self._state = "open"
                self._opened_at = time.time()


class BreakerDriver:
    """包装任意 Driver，只拦 decide 调用。Engine 完全无感知。"""

    def __init__(self, inner, breaker: CircuitBreaker) -> None:
        self.inner = inner
        self.breaker = breaker

    def decide(self, messages, runtime):
        self.breaker.before()
        try:
            decision = self.inner.decide(messages, runtime)
        except Exception:
            self.breaker.record_failure()
            raise
        self.breaker.record_success()
        return decision
```

- [ ] **Step 5: 实现 `app/guard/cost.py`**

```python
"""成本估算：单价为 0 时返回 0，不假装有价格。"""
from __future__ import annotations


def estimate(tokens_in: int, tokens_out: int, input_per_1k: float, output_per_1k: float) -> float:
    return round((max(0, tokens_in) / 1000.0) * input_per_1k
                 + (max(0, tokens_out) / 1000.0) * output_per_1k, 6)
```

- [ ] **Step 6: `runtime.py` 接入限流、闸门、熔断**

```python
import threading

from ..guard.breaker import BreakerDriver, CircuitBreaker

_breaker: CircuitBreaker | None = None
_sem: threading.BoundedSemaphore | None = None
_guard_lock = threading.Lock()


def breaker() -> CircuitBreaker:
    global _breaker
    if _breaker is None:
        with _guard_lock:
            if _breaker is None:
                c = cfg().guard
                _breaker = CircuitBreaker(c.breaker_failures, c.breaker_cooldown_s)
    return _breaker


def semaphore() -> threading.BoundedSemaphore:
    global _sem
    if _sem is None:
        with _guard_lock:
            if _sem is None:
                _sem = threading.BoundedSemaphore(max(1, cfg().guard.max_concurrency))
    return _sem


def make_engine(mode=None, overrides=None) -> Engine:
    ...
    else:
        driver = build_driver(cfg_)
        if cfg_.llm.provider != "fake":
            driver = BreakerDriver(driver, breaker())
    return Engine(cfg_, retriever=retriever(), driver=driver)
```

`reset_guard()`：配置变更后重建 breaker/semaphore（供 `put_config` 调用）。

- [ ] **Step 7: `chat.py` 接入配额与 429**

```python
from ..auth.deps import auth_store, require_owner
from ..guard.breaker import ServiceDegraded
from ..guard.limits import Limiter, RateLimited
from .runtime import STORE, cfg, make_engine, retriever, semaphore

_limiter: Limiter | None = None


def _limit() -> Limiter:
    global _limiter
    if _limiter is None:
        c = cfg().guard
        _limiter = Limiter(c.rpm, c.burst, c.daily_requests, c.daily_tokens)
    return _limiter


def _precheck(owner_id: str) -> None:
    g = cfg().guard
    if not g.enabled:
        return
    try:
        if not _limit().allow(owner_id):
            raise RateLimited("rpm", 20, "请求过于频繁，请稍后再试")
        used_r, used_t = auth_store().usage(owner_id)
        _limit().check_daily(owner_id, used_r, used_t)
    except RateLimited as e:
        raise HTTPException(429, e.detail,
                            headers={"Retry-After": str(e.retry_after_s)}) from e
```

`chat` 与 `chat_stream` 开头调用 `_precheck(owner_id)`，结束时 `auth_store().bump_usage(owner_id, res.tokens)`。

`chat_stream` 的 `work()` 捕获 `ServiceDegraded`：

```python
            except ServiceDegraded:
                res = _degraded(question, sid)
                message_id = _store.append(sid, "assistant", res.answer,
                                           [c.to_dict() for c in res.citations],
                                           {"status": "degraded", "gate": "llm_breaker"})
                q.put({"type": "result", "data": {**res.to_dict(), "session_id": sid,
                                                  "message_id": message_id}})
```

降级构造函数放 `chat.py`：

```python
def _degraded(question: str, sid: str) -> RunResult:
    from ..loop.engine import RunResult
    from ..verify.verdict import DISCLAIMER, Citation

    hits = retriever().search(question, top_k=3)
    citations = [
        Citation(article_id=h.article.id, law=h.article.law,
                 article_no=h.article.article_no,
                 article_no_cn=h.article.article_no_cn,
                 snippet=h.article.text[:120].replace("\n", " "))
        for h in hits
    ]
    answer = "模型服务暂时不可用，先为你列出可能相关的条文，请稍后重试或咨询执业律师。"
    if citations:
        answer += "\n\n已检索到的条文：\n" + "\n".join(f"- {c.article_id}" for c in citations)
    answer += "\n\n> " + DISCLAIMER
    return RunResult(status="degraded", answer=answer, citations=citations,
                     gate="llm_breaker", session_id=sid)
```

并发闸门：`chat` 里

```python
    sem = semaphore()
    if not sem.acquire(timeout=1.0):
        raise HTTPException(429, "系统繁忙，请稍后再试", headers={"Retry-After": "5"})
    try:
        res = ...
    finally:
        sem.release()
```

`chat_stream` 必须用同一把闸门，但释放点在生成器里（线程结束时）：

```python
@router.get("/stream")
def chat_stream(...):
    ...
    sem = semaphore()
    if not sem.acquire(timeout=1.0):
        raise HTTPException(429, "系统繁忙，请稍后再试", headers={"Retry-After": "5"})

    def work() -> None:
        try:
            ...
        finally:
            sem.release()
            q.put(None)
```

> 注意：原来 `finally` 里就是 `q.put(None)`，把 `sem.release()` 插在它前面，保证「队列收尾」与「释放闸门」同时发生。若路由函数在 acquire 之后、线程启动之前抛异常，需要在 except 里 release；用 `try/except: sem.release(); raise` 包住线程启动那两行。

- [ ] **Step 8: `public.py` 暴露熔断状态**

```python
    from .runtime import breaker
    ...
        "breaker": breaker().state,
```

- [ ] **Step 9: 跑测试 + 全量回归**

Run: `$PY -m pytest tests/test_guard.py tests/test_api.py tests/test_auth_api.py tests/test_session_owner.py -q`
Expected: 全绿。若已有用例因 `rpm=12` 被限流，在 `tests/conftest.py` 设 `os.environ["CIVIL_QA_GUARD_RPM"]="1000"` 并在 `load_config` 里支持该变量。

- [ ] **Step 10: 提交**

```bash
git add app/guard app/api/runtime.py app/api/chat.py app/api/admin.py app/api/public.py tests/test_guard.py tests/conftest.py
git commit -m "feat(guard): add token bucket quota, concurrency gate and LLM circuit breaker"
```

---

## Task 7: 成本 / 质量看板 / 反馈闭环 / 评测门禁

**Files:**
- Create: `app/api/quality.py`
- Create: `app/chat/feedback.py`
- Create: `scripts/eval_gate.py`
- Modify: `app/api/chat.py`（反馈接口）
- Modify: `app/api/server.py`
- Modify: `app/api/admin.py`（feedback 审核 / usage）
- Test: `tests/test_quality_feedback.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_quality_feedback.py
import pytest
from fastapi.testclient import TestClient

from app.api.server import app


@pytest.fixture()
def admin():
    with TestClient(app) as c:
        c.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
        yield c


def test_quality_endpoint(admin):
    body = admin.get("/api/monitor/quality?hours=24").json()
    assert "status" in body
    assert "feedback" in body


def test_feedback_flow(admin):
    anon = TestClient(app)
    r = anon.post("/api/chat", json={"question": "定金和订金有什么区别？"})
    body = r.json()
    fb = anon.post("/api/chat/feedback", json={
        "session_id": body["session_id"], "message_id": body["message_id"],
        "rating": -1, "reason": "wrong_conclusion", "comment": "结论反了",
    })
    assert fb.status_code == 200
    items = admin.get("/api/feedback").json()["items"]
    assert any(i["rating"] == -1 for i in items)
    fid = items[0]["id"]
    assert admin.patch(f"/api/feedback/{fid}", json={"status": "accepted"}).status_code == 200


def test_feedback_rejects_foreign_message(admin):
    anon = TestClient(app)
    r = anon.post("/api/chat", json={"question": "你好"})
    foreign = r.json()
    other = TestClient(app)
    fb = other.post("/api/chat/feedback", json={
        "session_id": foreign["session_id"], "message_id": foreign["message_id"], "rating": 1,
    })
    assert fb.status_code == 404
```

- [ ] **Step 2: 跑测试确认失败**

Run: `$PY -m pytest tests/test_quality_feedback.py -q`
Expected: FAIL（404）

- [ ] **Step 3: 反馈存储 `app/chat/feedback.py`**

```python
"""反馈存储：与业务会话同库（data/sessions.db），反馈是业务事实不是运行事实。"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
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


class FeedbackStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def upsert(self, session_id: str, message_id: int, owner_id: str,
               rating: int, reason: str = "", comment: str = "") -> int:
        with self._conn() as conn:
            cur = conn.execute(
                """INSERT INTO feedback(session_id, message_id, owner_id, rating, reason, comment, created_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(message_id, owner_id) DO UPDATE SET
                     rating=excluded.rating, reason=excluded.reason, comment=excluded.comment""",
                (session_id, message_id, owner_id, rating, reason, comment[:500], time.time()),
            )
            return int(cur.lastrowid)

    def list(self, status: str = "", limit: int = 50) -> list[dict]:
        sql = "SELECT * FROM feedback"
        params: list = []
        if status:
            sql += " WHERE status=?"
            params.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, limit))
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def review(self, fid: int, status: str, reviewer: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE feedback SET status=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                (status, reviewer, time.time(), fid),
            )
            return cur.rowcount > 0

    def stats(self) -> dict:
        with self._conn() as conn:
            row = conn.execute(
                """SELECT SUM(CASE WHEN rating=1 THEN 1 ELSE 0 END) up,
                          SUM(CASE WHEN rating=-1 THEN 1 ELSE 0 END) down
                   FROM feedback"""
            ).fetchone()
        up, down = int(row["up"] or 0), int(row["down"] or 0)
        total = up + down
        return {"up": up, "down": down, "useful_rate": round(up / total, 4) if total else None}
```

- [ ] **Step 4: 反馈接口（`chat.py` 加提交，`admin.py` 加审核）**

`chat.py`：

```python
class FeedbackReq(BaseModel):
    session_id: str
    message_id: int
    rating: int
    reason: str = ""
    comment: str = ""


@router.post("/feedback")
def feedback(req: FeedbackReq, owner_id: str = Depends(require_owner)) -> dict:
    if req.rating not in (1, -1):
        raise HTTPException(422, "rating 只能是 1 或 -1")
    if not _store.owns(req.session_id, owner_id):
        raise HTTPException(404, "会话不存在")
    if not _store.message_belongs(req.session_id, req.message_id, role="assistant"):
        raise HTTPException(404, "回答不存在")
    from ..chat.feedback import FeedbackStore
    fid = FeedbackStore(_store.path).upsert(
        req.session_id, req.message_id, owner_id, req.rating, req.reason, req.comment
    )
    return {"ok": True, "id": fid}
```

`ChatStore` 需补：

```python
    def message_belongs(self, sid: str, message_id: int, role: str = "") -> bool:
        sql = "SELECT 1 FROM messages WHERE id=? AND session_id=?"
        params: list = [message_id, sid]
        if role:
            sql += " AND role=?"
            params.append(role)
        with self._conn() as conn:
            return conn.execute(sql, params).fetchone() is not None
```

`admin.py`：

```python
@router.get("/feedback")
def list_feedback(status: str = "", limit: int = 50) -> dict:
    from ..chat.feedback import FeedbackStore
    items = FeedbackStore(_store.path).list(status=status, limit=limit)
    return {"items": items, "count": len(items)}


@router.patch("/feedback/{fid}")
def review_feedback(fid: int, body: dict, user: dict = Depends(require_admin)) -> dict:
    status = body.get("status", "")
    if status not in {"accepted", "rejected", "open"}:
        raise HTTPException(422, "status 非法")
    from ..chat.feedback import FeedbackStore
    ok = FeedbackStore(_store.path).review(fid, status, f"u:{user['id']}")
    if not ok:
        raise HTTPException(404, "反馈不存在")
    from ..auth.deps import auth_store
    auth_store().audit(actor=f"u:{user['id']}", role=user["role"],
                       action="feedback.review", target=str(fid), after={"status": status})
    return {"ok": True}


@router.get("/usage")
def usage(days: int = 7) -> dict:
    from ..auth.deps import auth_store
    from ..guard.cost import estimate
    cfg = _cfg()
    rows = auth_store().usage_range(days=days)
    mid = (cfg.pricing.input_per_1k + cfg.pricing.output_per_1k) / 2
    for r in rows:
        r["cost_estimate"] = estimate(r["tokens"], 0, mid, 0)
    return {"items": rows, "currency": cfg.pricing.currency,
            "priced": (cfg.pricing.input_per_1k + cfg.pricing.output_per_1k) > 0}
```

- [ ] **Step 5: 质量与成本接口 `app/api/quality.py`**

```python
"""质量看板：指标全部从现有 obs_traces / feedback 聚合，不新增埋点。"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Query

from ..auth.deps import require_admin
from .runtime import ROOT, STORE, cfg as _cfg

router = APIRouter(prefix="/api/monitor", tags=["quality"], dependencies=[Depends(require_admin)])


def _obs_rows(hours: float) -> list[dict]:
    path = ROOT / _cfg().observability.db_path
    if not path.exists():
        return []
    since = time.time() - hours * 3600
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """SELECT status, gate, latency_ms, rounds, attempts, tokens_in, tokens_out, provider, model
               FROM obs_traces WHERE kind='chat' AND started_at >= ?""",
            (since,),
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _pct(values: list[int], p: float) -> int:
    if not values:
        return 0
    values = sorted(values)
    idx = min(len(values) - 1, int(round((len(values) - 1) * p)))
    return int(values[idx])


@router.get("/quality")
def quality(hours: float = Query(24, gt=0, le=720)) -> dict:
    rows = _obs_rows(hours)
    total = len(rows)
    if not total:
        from ..chat.feedback import FeedbackStore
        return {"window_hours": hours, "available": bool(rows), "total": 0,
                "status": {}, "gate": {}, "latency_ms": {"p50": 0, "p95": 0},
                "refusal_rate": 0, "degrade_rate": 0, "retry_rate": 0, "avg_rounds": 0,
                "cost": {"total": 0.0, "currency": _cfg().pricing.currency, "priced": False},
                "feedback": FeedbackStore(STORE.path).stats()}

    status: dict[str, int] = {}
    gate: dict[str, int] = {}
    for r in rows:
        status[r["status"]] = status.get(r["status"], 0) + 1
        if r["gate"]:
            gate[r["gate"]] = gate.get(r["gate"], 0) + 1

    from ..guard.cost import estimate
    p = _cfg().pricing
    cost = sum(estimate(r["tokens_in"], r["tokens_out"], p.input_per_1k, p.output_per_1k) for r in rows)
    from ..chat.feedback import FeedbackStore
    return {
        "window_hours": hours,
        "available": True,
        "total": total,
        "status": status,
        "gate": gate,
        "refusal_rate": round(status.get("give_up", 0) / total, 4),
        "degrade_rate": round(status.get("degraded", 0) / total, 4),
        "retry_rate": round(sum(1 for r in rows if (r["attempts"] or 0) > 0) / total, 4),
        "latency_ms": {"p50": _pct([r["latency_ms"] for r in rows], 0.5),
                       "p95": _pct([r["latency_ms"] for r in rows], 0.95)},
        "avg_rounds": round(sum(r["rounds"] or 0 for r in rows) / total, 2),
        "cost": {"total": round(cost, 4), "currency": p.currency,
                 "priced": (p.input_per_1k + p.output_per_1k) > 0},
        "feedback": FeedbackStore(STORE.path).stats(),
    }
```

`server.py` 注册 `quality_router`。

- [ ] **Step 6: 评测门禁 `scripts/eval_gate.py`**

```python
"""离线结构回归门禁：只验证「改动没让评测通过率塌方」，不替代真实模型指标。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_config  # noqa: E402
from app.eval import run_eval  # noqa: E402
from app.loop.driver import FakeDriver  # noqa: E402
from app.loop.engine import Engine  # noqa: E402
from app.retrieval.hybrid import Retriever  # noqa: E402

TOLERANCE = 0.05


def main() -> int:
    cfg = load_config()
    cfg.retrieval.vector_enabled = False
    cfg.retrieval.rerank_enabled = False
    retriever = Retriever(cfg)
    summary = run_eval(
        cfg, mode="normal",
        engine_factory=lambda mode=None: Engine(cfg, retriever=retriever, driver=FakeDriver(mode="normal")),
    )
    # run_eval 返回 {"rows": [...], "summary": {...}}，通过率字段名是 completion_rate
    rate = float((summary.get("summary") or {}).get("completion_rate", 0.0))
    baseline_path = ROOT / "data" / "eval" / "baseline.json"
    if not baseline_path.exists():
        baseline_path.write_text(json.dumps({"completion_rate": rate}, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        print(f"[eval-gate] 已生成基线 completion_rate={rate:.3f}，请提交 {baseline_path}")
        return 0
    baseline = float(json.loads(baseline_path.read_text(encoding="utf-8")).get("completion_rate", 0.0))
    print(f"[eval-gate] 当前 {rate:.3f} / 基线 {baseline:.3f}（容差 {TOLERANCE}）")
    if rate < baseline - TOLERANCE:
        print("[eval-gate] 失败：通过率低于基线容差")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 7: 跑测试**

Run: `$PY -m pytest tests/test_quality_feedback.py -q`
Expected: `3 passed`

- [ ] **Step 8: 提交**

```bash
git add app/chat/feedback.py app/api/quality.py app/api/chat.py app/api/admin.py app/api/server.py scripts/eval_gate.py tests/test_quality_feedback.py
git commit -m "feat(ops): add feedback loop, quality dashboard and eval gate"
```

---

## Task 8: 前端（登录 / 守卫 / 反馈 / 质量卡）

**Files:**
- Create: `web/src/views/Login.vue`
- Modify: `web/src/api.js`
- Modify: `web/src/main.js`
- Modify: `web/src/App.vue`
- Modify: `web/src/views/Chat.vue`
- Modify: `web/src/views/Dashboard.vue`

- [ ] **Step 1: `api.js` 统一带 Cookie 与 401 处理**

```js
const BASE = '/api'

export class AuthError extends Error {}

async function raw(path, options = {}) {
  const res = await fetch(BASE + path, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    ...options
  })
  return res
}

async function req(path, options = {}) {
  const res = await raw(path, options)
  if (res.status === 401) throw new AuthError('未登录或登录已过期')
  if (!res.ok) {
    let detail = res.statusText
    try { const body = await res.json(); detail = body.detail || JSON.stringify(body) } catch (e) {}
    throw new Error(`${res.status} ${detail}`)
  }
  return res.json()
}

export const auth = {
  login: (username, password) => req('/auth/login', {
    method: 'POST', body: JSON.stringify({ username, password })
  }),
  logout: () => req('/auth/logout', { method: 'POST' }),
  me: () => req('/auth/me')
}

export const feedback = {
  submit: (payload) => req('/chat/feedback', { method: 'POST', body: JSON.stringify(payload) }),
  list: (status = '') => req(`/feedback?status=${encodeURIComponent(status)}`),
  review: (id, status) => req(`/feedback/${id}`, { method: 'PATCH', body: JSON.stringify({ status }) })
}
```

`monitor` 增加：

```js
  quality: (hours = 24) => req(`/monitor/quality?hours=${hours}`)
```

`openStream` 改为 `new EventSource(BASE + path, { withCredentials: true })`。

- [ ] **Step 2: `Login.vue`**

```vue
<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { auth } from '../api'

const router = useRouter()
const username = ref('admin')
const password = ref('')
const err = ref('')
const loading = ref(false)

async function submit() {
  err.value = ''
  loading.value = true
  try {
    await auth.login(username.value.trim(), password.value)
    router.replace('/admin/dashboard')
  } catch (e) {
    err.value = e.message.includes('401') ? '用户名或密码错误' : e.message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-wrap">
    <form class="card login-card" @submit.prevent="submit">
      <h2>管理控制台登录</h2>
      <p class="desc">民法典智能问答 · 仅授权人员可访问</p>
      <label>用户名<input v-model="username" autocomplete="username" /></label>
      <label>密码<input v-model="password" type="password" autocomplete="current-password" /></label>
      <div v-if="err" class="login-err">{{ err }}</div>
      <button class="btn primary" :disabled="loading">{{ loading ? '登录中…' : '登录' }}</button>
      <router-link to="/" class="login-back">← 返回问答页</router-link>
    </form>
  </div>
</template>
```

样式追加到 `web/src/styles.css`（沿用现有 CSS 变量）：

```css
.login-wrap { min-height: 100vh; display: grid; place-items: center; background: var(--bg); }
.login-card { width: 340px; display: flex; flex-direction: column; gap: 12px; padding: 26px; }
.login-card label { display: flex; flex-direction: column; gap: 6px; font-size: 13px; color: var(--muted); }
.login-card input { padding: 9px 10px; border-radius: 8px; border: 1px solid var(--line); background: var(--panel); color: var(--text); }
.login-err { color: var(--bad); font-size: 13px; }
.login-back { font-size: 12px; color: var(--muted); text-align: center; }
```

- [ ] **Step 3: `main.js` 路由与守卫**

```js
import Login from './views/Login.vue'
import { auth } from './api'

// routes 里加：
// { path: '/admin/login', component: Login, meta: { layout: 'blank', title: '登录' } }

router.beforeEach(async (to) => {
  if (!to.path.startsWith('/admin') || to.path === '/admin/login') return true
  try { await auth.me(); return true } catch (e) { return '/admin/login' }
})
```

`App.vue` 的 `isUser` 计算改为：

```js
const isUser = computed(() => route.meta.layout === 'user')
const isBlank = computed(() => route.meta.layout === 'blank')
```

模板首行：

```vue
<router-view v-if="isUser || isBlank" />
```

- [ ] **Step 4: `App.vue` 侧栏显示当前管理员 + 登出**

```js
import { auth } from './api'
import { useRouter } from 'vue-router'

const router = useRouter()
const me = ref(null)
const err = ref('')

async function logout() {
  try { await auth.logout() } catch (e) { /* 忽略 */ }
  me.value = null
  router.replace('/admin/login')
}

onMounted(async () => {
  try { health.value = await api.health() } catch (e) { health.value = { ok: false } }
  try { me.value = (await auth.me()).user } catch (e) { /* 守卫会处理 */ }
})
```

侧栏底部：

```vue
<div v-if="me" class="side-user">
  <span>{{ me.username }}</span>
  <button class="link" @click="logout">退出登录</button>
</div>
```

- [ ] **Step 5: `Chat.vue` 反馈按钮**

`onResult` 里保存 `message_id`：

```js
onResult(data) {
  messages.value[lastIndex].message_id = data.message_id
  ...
}
```

模板中 assistant 消息下：

```vue
<div v-if="m.role === 'assistant'" class="fb">
  <button :class="{ on: m.rating === 1 }" @click="rate(m, 1)">有用</button>
  <button :class="{ on: m.rating === -1 }" @click="openReason(m)">不准</button>
  <div v-if="m.asking" class="fb-reasons">
    <button v-for="r in reasons" :key="r.value" @click="rate(m, -1, r.value)">{{ r.label }}</button>
  </div>
</div>
```

逻辑：

```js
const reasons = [
  { value: 'wrong_article', label: '条文引错' },
  { value: 'wrong_conclusion', label: '结论不对' },
  { value: 'missing_info', label: '漏了关键点' },
  { value: 'too_long', label: '太啰嗦' },
  { value: 'other', label: '其他' }
]

async function rate(m, rating, reason = '') {
  if (!m.message_id) return
  m.asking = false
  m.rating = rating
  try {
    await feedback.submit({
      session_id: sessionId.value, message_id: m.message_id,
      rating, reason, comment: ''
    })
  } catch (e) { /* 反馈失败不打断问答 */ }
}
function openReason(m) { m.asking = true }
```

- [ ] **Step 6: `Dashboard.vue` 质量卡片**

```js
const quality = ref(null)
onMounted(async () => {
  try {
    const [s, t, q] = await Promise.all([api.stats(), api.traces(), monitor.quality(24)])
    stats.value = s; sessions.value = (t.sessions || []).slice(0, 6); quality.value = q
  } catch (e) { err.value = e.message } finally { loading.value = false }
})
```

模板追加四张卡（降级率 / 拒答率 / P95 / 今日成本 + 好评率），用现有 `.stat` 类：

```vue
<div class="grid grid-4" style="margin-bottom: 14px">
  <div class="stat"><div class="label">降级率</div><div class="value">{{ fmtPct(quality?.degrade_rate) }}</div></div>
  <div class="stat"><div class="label">拒答率</div><div class="value">{{ fmtPct(quality?.refusal_rate) }}</div></div>
  <div class="stat"><div class="label">P95 延迟</div><div class="value">{{ fmtMs(quality?.latency_ms?.p95) }}</div></div>
  <div class="stat"><div class="label">今日成本（估算）</div><div class="value">{{ quality?.cost?.priced ? quality.cost.total : '—' }}</div><div class="foot">好评率 {{ fmtPct(quality?.feedback?.useful_rate) }}</div></div>
</div>
```

补 import：`import { api, monitor, fmtPct, fmtMs, statusMeta } from '../api'`。

- [ ] **Step 7: 构建并验证**

```bash
$PY scripts/build_web.py
$PY -m app.cli serve &
curl -s http://127.0.0.1:8000/ | head -5
```

Expected: `web/dist` 更新，首页返回 HTML。浏览器验证：`/admin/dashboard` 未登录跳 `/admin/login`；登录后正常；`/` 匿名问答正常；点踩后 `/api/feedback` 有记录。

- [ ] **Step 8: 提交**

```bash
git add web/src/api.js web/src/main.js web/src/App.vue web/src/views/Login.vue web/src/views/Chat.vue web/src/views/Dashboard.vue web/src/styles.css web/dist
git commit -m "feat(web): add admin login, route guard, feedback buttons and quality cards"
```

---

## Task 9: 全量回归与文档

**Files:**
- Modify: `README.md`
- Create: `SYNC-2026-10-21-企业级基座.md`

- [ ] **Step 1: 跑全量测试**

Run: `$PY -m pytest -q`
Expected: 全绿。记录通过数（不要写死进 README，写「见最近一次运行」）。

- [ ] **Step 2: 评测门禁冒烟**

Run: `$PY scripts/eval_gate.py`
Expected: 首次生成 `data/eval/baseline.json`；再次运行输出当前/基线对比并 exit 0。

- [ ] **Step 3: 手工验收（按 spec §9）**

逐条执行 §9 的 6 项，特别是越权隔离与 429。

- [ ] **Step 4: 更新 README**

在「四、当前状态」表格追加 7 行：

```markdown
| 身份与鉴权 | ✅ | 匿名 owner + 管理端登录（scrypt + opaque Cookie 会话） |
| 会话归属 | ✅ | 按 owner 隔离，跨会话访问返回 404 |
| 审计 | ✅ | 登录、配置变更、索引重载、越权访问 |
| PII 脱敏 | ✅ | 手机/身份证/银行卡/邮箱入模前替换 |
| 限流配额 | ✅ | 令牌桶 + 日额度 + 并发闸门（单实例内存实现） |
| 熔断降级 | ✅ | LLM 连续失败后降级为「已检索条文 + 提示」 |
| 反馈闭环 | ✅ | 点赞/点踩 → 待审队列 → 评测候选 |
```

在「九、下一步」之前插入：

```markdown
## 八点五、企业级基座

- 首次启动会生成管理员凭证：设置 `CIVIL_QA_ADMIN_USER` / `CIVIL_QA_ADMIN_PASSWORD`，
  或让系统随机生成并写入 `data/bootstrap_admin.txt`。
- 管理端登录：`/admin/login`；未登录访问 `/admin/*` 自动跳转。
- 用户端匿名可用，会话按浏览器 Cookie 隔离。
- 配额与熔断参数见 `config.yaml` 的 `guard` 段；单价见 `pricing` 段（默认 0 表示不计价）。
- 评测门禁：`python scripts/eval_gate.py`。
```

- [ ] **Step 5: 写同步文档**

`SYNC-2026-10-21-企业级基座.md` 记录：新增模块清单、接口变更（`/api/chat` 迁出、`/api/health` 公开）、表结构变更、迁移注意（老会话 `owner_id=''` 仅管理端可见）、测试环境变量、未做项（P2）。

- [ ] **Step 6: 提交**

```bash
git add README.md "SYNC-2026-10-21-企业级基座.md" data/eval/baseline.json
git commit -m "docs: document enterprise baseline and sync handoff"
```

---

## 任务依赖图

```
Task 1 (config+pii)
   └─> Task 2 (auth store)
         └─> Task 3 (runtime+middleware+login+split routers)
               ├─> Task 4 (session ownership)
               ├─> Task 5 (audit)
               └─> Task 6 (guard)
                     └─> Task 7 (quality+feedback+eval gate)
                           └─> Task 8 (frontend)
                                 └─> Task 9 (regression+docs)
```

Task 4/5/6 都改 `chat.py` 或 `admin.py`，**必须串行**，不要并行派发。

## 回滚方案

每个 Task 一个 commit，回滚按 commit 逆序 `git revert`。若只想关掉某项能力：

| 能力 | 关闭方式 | 影响 |
|---|---|---|
| 限流配额 | `config.yaml` `guard.enabled: false` | 其他能力不受影响 |
| 熔断 | `guard.breaker_failures` 设为极大值 | 降级路径不再触发 |
| PII 脱敏 | `security.mask_pii: false` | 仅关闭入模/落库替换 |
| 成本展示 | `pricing` 保持 0 | 前端显示 `—` |

鉴权**不提供全局关闭开关**：管理端无鉴权是 P0 风险，需要关闭时只能回滚代码。
