"""运营闸门的跨进程持久化后端（**默认关闭**）。

为什么需要
----------
app/guard/limiter.py 的 TokenBucket 是进程内字典：N 个 worker 各有一份，
限流实际生效值是配置值的 N 倍。本模块把桶与日用量落进一个旁路 SQLite 库（WAL），
让多个 worker 共享同一批桶、同一份当日用量。

现状校准（与任务卡描述不同，以代码为准）
--------------------------------------
任务卡称「多 worker 下日配额各算各的、可被绕过 N 倍」。实读 app/auth/store.py
::bump_usage / usage_on：日用量本来就写 `data/auth.db` 的 usage_daily 表，且用
`INSERT ... ON CONFLICT DO UPDATE SET requests = requests + excluded.requests`
做原子自增，auth.db 又是文件级共享——**配额计数本来就跨进程**。真正的进程内缺口
只有限流桶。本模块仍然带上日用量表，目的是让「限流 + 配额」在开启后同源同库、
判定读路径不再依赖身份库可用性；配额语义与 auth.db 版本逐字一致（见 usage_on）。

开关语义
--------
只认 `CIVIL_QA_GUARD_BACKEND=sqlite`（大小写与首尾空白容错）。
未设 / 空 / `memory` / `off` / `0` / `none` → 完全旧路径：本模块**不会被 import**
（守卫见 app/guard/__init__.py::usage_backend），不建表、不打开数据库、不建目录。
其它取值（如 `redis`）不静默接受：留一条 warning 后回退 memory——静默回退会让
「以为开了持久化」的部署被当成已生效。

库路径
------
`CIVIL_QA_GUARD_DB` 覆盖，默认 `<repo>/data/guard_usage.db`（与 data/auth.db 同级旁路）。

日配额时区口径（重要）
----------------------
**本地时区**（`time.localtime`）的自然日 `YYYY-MM-DD`，与既有
app/guard/quota.py::today 完全一致——本模块直接复用该函数，不另立第二套口径。
理由：
  1) 既有 `data/auth.db::usage_daily.day` 里全部是本地日期写下的历史键；改 UTC 会让
     同一天在库里出现两个键（跨零点前后各算一半），额度要么翻倍、要么提前耗尽；
  2) 「今日额度」是给用户看的运营概念，按本地日界解释才不出现「早上 8 点突然重置」
     （UTC+8 下 UTC 日界正落在 08:00）。
口径变更必须同时迁移既有 day 键，不在本模块单方面决定。测试用注入 now 钉住
（tests/test_guard_persist.py::test_day_key_is_local_date）。

并发正确性
----------
* 日用量：复合主键 `(owner_id, day)` + `ON CONFLICT DO UPDATE` 原子自增；
  两个连接各 bump N 次 → 2N，不丢计数（WAL + busy_timeout + 锁竞争退避重试）。
* 令牌桶：`BEGIN IMMEDIATE` 事务内「读-补令牌-扣减-写回」，写锁前置，
  避免「先读后写」升级失败造成的 lost update。

降级纪律
--------
任何 sqlite3.Error / OSError / 其它异常都**不得**冒泡到 /api/chat：
记 logging.warning（同名操作 30s 内只报一次，避免锁竞争时刷屏）后，本次退回
进程内实现（内存令牌桶 + auth.db 用量），并累计 `degraded` 供观测。
降级方向是「放行优先」：闸门是运营手段、不是安全边界，
把问答打成 500 的代价远大于一次短暂配额失控。

镜像写
------
成功写入旁路库后，再 best-effort 镜像写一次 auth.db 的 usage_daily：
  - /api/quality 的用度看板仍读 auth.db，不镜像会在开启后显示 0（看板侧接线超出
    本任务写域，未改）；
  - 降级回退到 auth.db 读用量时，当日已用额度不会归零，配额语义连续。
镜像失败只告警（计 `mirror_failed`），不影响以旁路库为准的判定。
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from .limiter import Limiter
from .quota import today

ROOT = Path(__file__).resolve().parents[2]
ENV_BACKEND = "CIVIL_QA_GUARD_BACKEND"
ENV_DB = "CIVIL_QA_GUARD_DB"
DEFAULT_DB = ROOT / "data" / "guard_usage.db"

# 两张表各自对应一个进程内实现：
#   guard_usage_daily ← app/auth/store.py::usage_daily（配额）
#   guard_buckets     ← app/guard/limiter.py::TokenBucket（限流）
# 复合主键是并发正确性的前提：ON CONFLICT 的原子自增需要唯一键才能落到同一行。
SCHEMA = """
CREATE TABLE IF NOT EXISTS guard_usage_daily (
    owner_id TEXT NOT NULL,
    day TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (owner_id, day)
);
CREATE TABLE IF NOT EXISTS guard_buckets (
    bucket_key TEXT PRIMARY KEY,
    tokens REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""

_UPSERT_USAGE = (
    "INSERT INTO guard_usage_daily(owner_id, day, requests, tokens, updated_at) VALUES (?,?,?,?,?)"
    " ON CONFLICT(owner_id, day) DO UPDATE SET"
    " requests = requests + excluded.requests,"
    " tokens = tokens + excluded.tokens,"
    " updated_at = excluded.updated_at"
)

log = logging.getLogger(__name__)
_LOG_INTERVAL_S = 30.0


def db_path() -> Path:
    """库路径：`CIVIL_QA_GUARD_DB` 优先，否则 data/ 旁路默认值。"""
    raw = (os.getenv(ENV_DB) or "").strip()
    return Path(raw) if raw else DEFAULT_DB


def _is_lock_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _safe_rollback(conn: sqlite3.Connection | None) -> None:
    if conn is None:
        return
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


class SqliteUsageBackend:
    """限流桶 + 日用量 的跨进程后端；所有公开方法都不抛异常。"""

    def __init__(self, path: str | Path | None = None, *, timeout_s: float = 5.0,
                 retries: int = 4, mirror: bool = True) -> None:
        self.path = Path(path) if path is not None else db_path()
        self.timeout_s = max(0.1, float(timeout_s))
        self.retries = max(1, int(retries))
        # mirror=False 只给并发/时区用例用：把 auth.db 从被测路径上摘掉，
        # 避免身份库写竞争干扰「复合主键原子自增」这一条断言。
        self.mirror = bool(mirror)
        self.degraded = 0          # 权威路径降级次数（bump/allow/usage_on 失败）
        self.mirror_failed = 0     # 镜像写失败次数（不影响权威判定）
        self.failures: dict[str, int] = {}   # 按操作分桶的降级次数，便于定位是哪一步坏了
        self.last_error = ""
        self._ready = False
        self._lock = threading.Lock()
        self._last_log: dict[str, float] = {}
        self._mem: Limiter | None = None
        self._mem_params: tuple[int, int, int, int] | None = None

    # ---------- 连接与建表 ----------

    def _connect(self) -> sqlite3.Connection:
        # isolation_level=None：显式管理事务，避免隐式 BEGIN 与 BEGIN IMMEDIATE 打架。
        conn = sqlite3.connect(self.path, timeout=self.timeout_s, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={int(self.timeout_s * 1000)}")
        return conn

    def _ensure_ready(self) -> None:
        """首次操作才建目录/建表/开 WAL：关态不会走到这里（守卫测试钉住）。"""
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            delay = 0.02
            last: BaseException | None = None
            for _ in range(self.retries):
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    with closing(self._connect()) as conn:
                        conn.execute("PRAGMA journal_mode=WAL")
                        conn.executescript(SCHEMA)
                    self._ready = True
                    return
                except sqlite3.OperationalError as exc:
                    last = exc
                    if not _is_lock_error(exc):
                        raise
                    time.sleep(delay)
                    delay *= 2
            if last is not None:
                raise last

    def startup_probe(self) -> bool:
        """启动自检：库打不开/建表失败就返回 False，调用方据此走原路径。

        为什么要单独一步：库路径写错（或 data/ 不可写）时若等到第一次 bump 才发现，
        前端每个请求都会先撞一次坏库再降级。这里一次失败就记 warning 并冷却。
        """
        try:
            self._ensure_ready()
            return True
        except Exception as exc:  # noqa: BLE001 自检失败只能是「关掉后端」
            self._degrade("probe", exc)
            return False

    # ---------- 降级 ----------

    def _degrade(self, op: str, exc: BaseException) -> None:
        now = time.time()
        with self._lock:
            self.failures[op] = self.failures.get(op, 0) + 1
            if op == "mirror":
                self.mirror_failed += 1
            else:
                self.degraded += 1
            self.last_error = f"{op}: {exc}"
            quiet = now - self._last_log.get(op, 0.0) < _LOG_INTERVAL_S
            if not quiet:
                self._last_log[op] = now
        if not quiet:
            log.warning(
                "运营闸门持久化后端降级（%s）：%s；本次退回进程内实现（%s）",
                op, exc, self.path,
            )

    def _fallback_limiter(self, guard_cfg) -> Limiter:
        params = (int(guard_cfg.rpm), int(guard_cfg.burst), int(guard_cfg.ip_rpm), int(guard_cfg.ip_burst))
        with self._lock:
            if self._mem is None or self._mem_params != params:
                self._mem = Limiter(*params)
                self._mem_params = params
            return self._mem

    def _fallback_bump(self, owner_id: str, requests: int, tokens: int, day: str) -> None:
        try:
            from ..auth.deps import auth_store

            auth_store().bump_usage(owner_id, requests=requests, tokens=tokens, day=day)
        except Exception as exc:  # noqa: BLE001 降级里的降级也不能抛
            self._degrade("fallback_bump", exc)

    def _fallback_usage(self, owner_id: str, day: str) -> dict:
        try:
            from ..auth.deps import auth_store

            return auth_store().usage_on(owner_id, day=day)
        except Exception as exc:  # noqa: BLE001
            self._degrade("fallback_usage", exc)
            return {"requests": 0, "tokens": 0}

    # ---------- 写 ----------

    def _write(self, sql: str, params: tuple) -> None:
        delay = 0.02
        last: BaseException | None = None
        for _ in range(self.retries):
            try:
                with closing(self._connect()) as conn:
                    conn.execute(sql, params)
                return
            except sqlite3.OperationalError as exc:
                last = exc
                if not _is_lock_error(exc):
                    raise
                time.sleep(delay)
                delay *= 2
        if last is not None:
            raise last

    def bump(self, owner_id: str, requests: int = 0, tokens: int = 0,
             now: float | None = None) -> bool:
        """累加当日用量；返回是否走了持久化后端（False = 已降级）。"""
        ts = now if now is not None else time.time()
        day = today(ts)
        try:
            self._ensure_ready()
            self._write(_UPSERT_USAGE, (owner_id, day, int(requests), int(tokens), ts))
        except Exception as exc:  # noqa: BLE001 降级必须吃下所有异常
            self._degrade("bump", exc)
            self._fallback_bump(owner_id, int(requests), int(tokens), day)
            return False
        if self.mirror:
            try:
                from ..auth.deps import auth_store

                auth_store().bump_usage(owner_id, requests=int(requests), tokens=int(tokens), day=day)
            except Exception as exc:  # noqa: BLE001 镜像失败不影响权威计数
                self._degrade("mirror", exc)
        return True

    def _take(self, key: str, rpm: int, burst: int, now: float) -> bool:
        capacity = float(max(1, int(burst)))
        rate = max(1, int(rpm)) / 60.0
        delay = 0.02
        last: BaseException | None = None
        for _ in range(self.retries):
            conn: sqlite3.Connection | None = None
            try:
                conn = self._connect()
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT tokens, updated_at FROM guard_buckets WHERE bucket_key=?", (key,)
                ).fetchone()
                if row is None:
                    tokens = capacity
                else:
                    elapsed = max(0.0, now - float(row["updated_at"]))
                    tokens = min(capacity, float(row["tokens"]) + elapsed * rate)
                allowed = tokens >= 1.0
                if allowed:
                    tokens -= 1.0
                # 未放行也要写回「补满后的令牌 + updated_at」：否则这段已消耗的
                # elapsed 会在下一次计算里被重复累加，桶被凭空灌满。
                conn.execute(
                    "INSERT INTO guard_buckets(bucket_key, tokens, updated_at) VALUES (?,?,?)"
                    " ON CONFLICT(bucket_key) DO UPDATE SET tokens=excluded.tokens,"
                    " updated_at=excluded.updated_at",
                    (key, tokens, now),
                )
                conn.execute("COMMIT")
                return allowed
            except sqlite3.OperationalError as exc:
                last = exc
                _safe_rollback(conn)
                if not _is_lock_error(exc):
                    raise
                time.sleep(delay)
                delay *= 2
            finally:
                if conn is not None:
                    conn.close()
        if last is not None:
            raise last
        return False

    def allow(self, owner_id: str, ip: str, guard_cfg, now: float | None = None) -> tuple[bool, str]:
        """返回 (是否放行, 超限维度)；两个桶都要通过，与进程内 Limiter 同语义。"""
        ts = now if now is not None else time.time()
        try:
            self._ensure_ready()
            if not self._take(f"owner:{owner_id}", guard_cfg.rpm, guard_cfg.burst, ts):
                return False, "owner"
            if not self._take(f"ip:{ip}", guard_cfg.ip_rpm, guard_cfg.ip_burst, ts):
                return False, "ip"
            return True, ""
        except Exception as exc:  # noqa: BLE001
            self._degrade("allow", exc)
            return self._fallback_limiter(guard_cfg).allow(owner_id, ip, ts)

    # ---------- 读 ----------

    def usage_on(self, owner_id: str, day: str | None = None, now: float | None = None) -> dict:
        key = day or today(now)
        try:
            self._ensure_ready()
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT requests, tokens FROM guard_usage_daily WHERE owner_id=? AND day=?",
                    (owner_id, key),
                ).fetchone()
        except Exception as exc:  # noqa: BLE001
            self._degrade("usage_on", exc)
            return self._fallback_usage(owner_id, key)
        if row is None:
            return {"requests": 0, "tokens": 0}
        return {"requests": int(row["requests"]), "tokens": int(row["tokens"])}


_backend: SqliteUsageBackend | None = None
_backend_lock = threading.Lock()


def get_backend() -> SqliteUsageBackend:
    """进程级单例。只有开关打开时才会被调用（见 app/guard/__init__.py）。"""
    global _backend
    if _backend is not None:
        return _backend
    with _backend_lock:
        if _backend is None:
            _backend = SqliteUsageBackend()
        return _backend


def reset_backend() -> None:
    """丢弃单例：测试改 env/库路径后必须调用。"""
    global _backend
    with _backend_lock:
        _backend = None
