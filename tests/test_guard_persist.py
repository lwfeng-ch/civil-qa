"""跨进程持久化后端的守卫：关态等价、开关语义、并发原子性、失败降级、时区口径。

为什么这个文件必须存在
--------------------
本仓库的惯例是「可能影响既有行为的实验性逻辑一律开关化、默认关，并有测试守住
关态等价」（见 AGENTS.md §6.3）。运营闸门是问答主链路前面的拦截器，一旦后端默认
打开或降级路径抛错，代价是整站 500 或额度被静默放大 —— 所以这里既钉住「关态什么
都不做」，也钉住「开态坏了也绝不能 500」。

用例分组：
  1. 关态等价（不 import、不建表、不建目录、返回 None、走原路径）
  2. 开关取值语义（sqlite / memory / 空 / 未知值）
  3. 并发原子自增：两个**独立 sqlite 连接**各 bump N 次 → 恰好 2N
  4. 失败降级：库打不开 / 锁超时 → 问答请求仍 200，且留 warning
  5. 日配额时区口径：本地日期，注入 now 钉住
"""
from __future__ import annotations

import dataclasses
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import runtime
from app.auth.deps import auth_store
from app.guard import (
    BACKEND_ENV,
    backend_configured,
    guard_allow,
    guard_usage_on,
    reset_guard,
    reset_usage_backend,
    usage_backend,
)
from app.guard.persist import ENV_DB, SqliteUsageBackend
from app.guard.quota import today

_QUESTION = "定金和订金有什么区别？"
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean_backend():
    """每个用例前后都把开关、单例、闸门配置还原，避免互相污染。"""
    guard = runtime.cfg().guard
    snapshot = dataclasses.replace(guard)
    reset_guard()
    auth_store().reset_usage()
    yield
    for field in snapshot.__dataclass_fields__:
        setattr(guard, field, getattr(snapshot, field))
    reset_guard()
    auth_store().reset_usage()


@pytest.fixture
def backend(tmp_path, monkeypatch):
    """直连被测后端的构造器：默认 mirror=False 把 auth.db 摘出被测断言。"""
    monkeypatch.setenv(BACKEND_ENV, "sqlite")

    def _make(mirror: bool = False, **kw) -> SqliteUsageBackend:
        return SqliteUsageBackend(tmp_path / "guard_usage.db", mirror=mirror, **kw)

    return _make


def _use_env_backend(monkeypatch, tmp_path) -> None:
    """把进程级单例指向 tmp 库：走 /api/chat 的用例必须这样隔离。"""
    monkeypatch.setenv(BACKEND_ENV, "sqlite")
    monkeypatch.setenv(ENV_DB, str(tmp_path / "guard_usage.db"))
    reset_usage_backend()


def _set_guard(**kw):
    g = runtime.cfg().guard
    for k, v in kw.items():
        setattr(g, k, v)
    # conftest 里 CIVIL_QA_GUARD=0，用例必须显式打开闸门
    g.enabled = kw.get("enabled", True)
    reset_guard()


def _chat(client: TestClient, question: str = _QUESTION, mode: str = "normal"):
    return client.post("/api/chat", json={"question": question, "mode": mode})


# ---------------- 1. 关态等价 ----------------


def _downgrade_msgs(caplog) -> list[str]:
    """把 caplog 的 record 拍平成最终文案：record.getMessage() 才会套用 %s 参数。"""
    return [rec.getMessage() for rec in caplog.records]


def test_backend_off_by_default(monkeypatch):
    """未设 env：配置为关、入口返回 None，且 persist 模块没被 import。"""
    # 同进程里别的用例可能已经 import 过 persist（它不会自己建库/建表），
    # 所以先摘掉再断言「关态不 import」——这才是这条守卫真正要钉的行为。
    sys.modules.pop("app.guard.persist", None)
    reset_usage_backend()
    monkeypatch.delenv(BACKEND_ENV, raising=False)
    assert backend_configured() is False
    assert usage_backend() is None
    assert "app.guard.persist" not in sys.modules, "关态不得加载持久化模块"


def test_backend_off_never_imports_persist_in_fresh_process(monkeypatch):
    """关态等价的最强形态：干净子进程里 import app.guard 后 persist 不在 sys.modules。

    同进程用例无法证明「没人提前 import 过」，这里用独立解释器把这条钉死。
    """
    env = {k: v for k, v in os.environ.items() if k != BACKEND_ENV}
    script = (
        "import sys; import app.guard as g; "
        "assert g.backend_configured() is False; "
        "assert g.usage_backend() is None; "
        "print('persist_loaded=' + str('app.guard.persist' in sys.modules))"
    )
    out = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert "persist_loaded=False" in out.stdout, out.stdout[-2000:]


def test_backend_off_writes_nothing(monkeypatch, tmp_path):
    """关态不建库、不建目录：把 env 指向一个不存在的深层路径也没人碰它。"""
    monkeypatch.delenv(BACKEND_ENV, raising=False)
    target = tmp_path / "nested" / "guard_usage.db"
    monkeypatch.setenv(ENV_DB, str(target))
    reset_usage_backend()

    assert usage_backend() is None
    assert not target.exists()
    assert not target.parent.exists(), "关态不得建目录"


def test_backend_off_rate_and_quota_use_inprocess_path(monkeypatch, anon_client, index_ready):
    """关态下 /api/chat 的限流与配额仍走进程内实现：阈值表现与改动前一致。"""
    sys.modules.pop("app.guard.persist", None)
    reset_usage_backend()
    monkeypatch.delenv(BACKEND_ENV, raising=False)
    _set_guard(rpm=1, burst=1, ip_rpm=1000, ip_burst=1000, daily_requests=1000, daily_tokens=10**9)

    assert _chat(anon_client).status_code == 200
    r = _chat(anon_client)
    assert r.status_code == 429
    assert "频繁" in r.json()["detail"]

    # 配额计数仍落在 auth.db 的 usage_daily（原路径），且入口不碰 persist
    owner = anon_client.cookies.get("civilqa_owner")
    assert owner
    assert auth_store().usage_on(owner)["requests"] == 1
    assert "app.guard.persist" not in sys.modules


def test_backend_off_guard_allow_matches_limiter(monkeypatch):
    """关态 guard_allow 与直接调进程内 Limiter 逐位等价（同一 now、同一参数）。"""
    monkeypatch.delenv(BACKEND_ENV, raising=False)
    g = dataclasses.replace(runtime.cfg().guard, rpm=3, burst=2, ip_rpm=1000, ip_burst=1000)
    reset_guard()
    from app.guard import limiter

    now = 5000.0
    inproc = limiter()
    for i in range(3):
        expected = inproc.allow("a_off", "1.1.1.1", now + i * 0.001)
        actual = guard_allow("a_off", "1.1.1.1", g, now + i * 0.001)
        assert actual == expected


# ---------------- 2. 开关取值语义 ----------------


@pytest.mark.parametrize("value", ["", "memory", "off", "0", "none", "false", "disabled", "  ", "MEMORY"])
def test_memory_aliases_keep_old_behaviour(monkeypatch, value):
    monkeypatch.setenv(BACKEND_ENV, value)
    assert backend_configured() is False
    assert usage_backend() is None


def test_sqlite_value_enables_backend(monkeypatch, tmp_path):
    monkeypatch.setenv(BACKEND_ENV, " sqlite ")
    monkeypatch.setenv(ENV_DB, str(tmp_path / "guard_usage.db"))
    reset_usage_backend()
    try:
        assert backend_configured() is True
        backend = usage_backend()
        assert backend is not None
        assert backend.path == tmp_path / "guard_usage.db"
    finally:
        reset_usage_backend()


def test_unknown_value_warns_and_falls_back(monkeypatch, caplog):
    """未知取值（如 redis）不静默接受：留 warning 并回退进程内实现。"""
    monkeypatch.setenv(BACKEND_ENV, "redis")
    with caplog.at_level(logging.WARNING, logger="app.guard"):
        assert backend_configured() is False
    assert any("不是已知后端" in msg for msg in _downgrade_msgs(caplog))
    assert usage_backend() is None


# ---------------- 3. 并发原子自增（真跑两个连接） ----------------


def test_two_connections_bump_n_times_sum_is_2n(backend):
    """两个**独立连接**各 bump N 次，最终计数必须恰好 2N（不是 mock）。"""
    b = backend()
    n = 50
    errors: list[BaseException] = []

    def worker() -> None:
        conn_backend = backend()  # 每个线程自己的连接/实例
        try:
            for _ in range(n):
                assert conn_backend.bump("a_race", requests=1, tokens=3) is True
        except BaseException as exc:  # noqa: BLE001 线程里的异常要带回主线程
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors, errors

    assert b.usage_on("a_race") == {"requests": 2 * n, "tokens": 6 * n}
    assert b.degraded == 0, f"并发写不应触发降级：{b.last_error}"


def test_bump_uses_composite_primary_key(backend, tmp_path):
    """复合主键 (owner_id, day)：同一 owner 不同日、不同 owner 同日互不覆盖。"""
    b = backend()
    assert b.bump("a_1", requests=2, tokens=5, now=time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))) is True
    assert b.bump("a_1", requests=1, tokens=1, now=time.mktime((2026, 12, 2, 12, 0, 0, 0, 0, -1))) is True
    assert b.bump("a_2", requests=7, tokens=0, now=time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))) is True
    assert b.usage_on("a_1", day="2026-12-01") == {"requests": 2, "tokens": 5}
    assert b.usage_on("a_1", day="2026-12-02") == {"requests": 1, "tokens": 1}
    assert b.usage_on("a_2", day="2026-12-01") == {"requests": 7, "tokens": 0}

    with sqlite3.connect(tmp_path / "guard_usage.db") as conn:
        pk = [r for r in conn.execute("PRAGMA table_info(guard_usage_daily)") if r[5]]
    assert {r[1] for r in pk} == {"owner_id", "day"}, "并发自增依赖复合主键"


def test_wal_mode_is_enabled(backend, tmp_path):
    b = backend()
    assert b.bump("a_wal", requests=1) is True
    with sqlite3.connect(tmp_path / "guard_usage.db") as conn:
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"


# ---------------- 4. 令牌桶：跨实例共享 + 降级 ----------------


def test_rate_buckets_are_shared_across_instances(backend):
    """两个后端实例（模拟两个 worker）共享同一个桶：burst 不被放大 2 倍。"""
    g = dataclasses.replace(runtime.cfg().guard, rpm=12, burst=2, ip_rpm=1000, ip_burst=1000)
    a1, a2 = backend(), backend()
    now = 9000.0
    assert a1.allow("a_tok", "1.1.1.1", g, now)[0] is True
    assert a2.allow("a_tok", "1.1.1.1", g, now)[0] is True
    # 单进程实现下这里会是 True（每进程各 2 个令牌，共 4 个）
    ok, scope = a1.allow("a_tok", "1.1.1.1", g, now)
    assert ok is False and scope == "owner"


def test_rate_bucket_refills_over_time(backend):
    """补令牌按 updated_at 线性补齐；被拒也要写回 updated_at，不重复累加 elapsed。"""
    g = dataclasses.replace(runtime.cfg().guard, rpm=60, burst=1, ip_rpm=1000, ip_burst=1000)
    b = backend()
    assert b.allow("a_refill", "1.1.1.1", g, 100.0)[0] is True
    assert b.allow("a_refill", "1.1.1.1", g, 100.1)[0] is False
    assert b.allow("a_refill", "1.1.1.1", g, 101.1)[0] is True


def test_degrade_on_broken_db_falls_back_to_memory(backend, tmp_path, monkeypatch):
    """库路径不可用（父路径是个文件）→ allow/bump 降级到进程内实现，计数不丢。"""
    broken = tmp_path / "not_a_dir"
    broken.write_text("x", encoding="utf-8")
    b = SqliteUsageBackend(broken / "guard_usage.db", mirror=False)
    g = dataclasses.replace(runtime.cfg().guard, rpm=1000, burst=10, ip_rpm=1000, ip_burst=10)

    assert b.startup_probe() is False
    assert b.failures.get("probe") == 1
    assert b.allow("a_broken", "1.1.1.1", g) == (True, "")
    assert b.bump("a_broken", requests=1) is False, "已降级时 bump 必须回报 False"
    assert b.degraded >= 3, "probe / allow / bump 三步各自都要留痕"
    assert {"probe", "allow", "bump"} <= set(b.failures)


def test_degrade_on_lock_timeout_falls_back(backend, tmp_path):
    """另一个连接持有写锁 → BEGIN IMMEDIATE 超时后降级，不抛异常。"""
    b = backend()
    b.bump("a_init", requests=1)  # 先建表
    g = dataclasses.replace(runtime.cfg().guard, rpm=1000, burst=5, ip_rpm=1000, ip_burst=5)

    holder = sqlite3.connect(tmp_path / "guard_usage.db", timeout=1)
    holder.execute("PRAGMA journal_mode=WAL")
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("UPDATE guard_usage_daily SET requests=requests WHERE owner_id='a_init'")
    try:
        ok, scope = b.allow("a_lock", "1.1.1.1", g)
        assert ok is True, "锁超时必须降级放行，不能把用户拦下"
        assert scope == ""
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert b.degraded >= 1, "锁超时必须留痕"


# ---------------- 5. 失败降级：/api/chat 绝不 500 ----------------


def test_chat_survives_backend_failure(monkeypatch, tmp_path, anon_client, index_ready, caplog):
    """后端整体故障时，问答请求仍然 200 走通（这是旁路纪律的红线）。"""
    broken = tmp_path / "not_a_dir"
    broken.write_text("x", encoding="utf-8")
    monkeypatch.setenv(BACKEND_ENV, "sqlite")
    monkeypatch.setenv(ENV_DB, str(broken / "guard_usage.db"))
    reset_usage_backend()
    _set_guard(rpm=1000, burst=1000, ip_rpm=1000, ip_burst=1000,
               daily_requests=1000, daily_tokens=10**9)
    with caplog.at_level(logging.WARNING):
        r = _chat(anon_client)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["status"] in {"passed", "degraded", "blocked"}
    msgs = _downgrade_msgs(caplog)
    assert any("降级" in msg for msg in msgs), f"降级必须留痕，实际日志：{msgs}"


def test_chat_runs_with_backend_enabled(monkeypatch, tmp_path, anon_client, index_ready):
    """后端正常时问答照常通过，且用量写进旁路库（而不是只写 auth.db）。"""
    _use_env_backend(monkeypatch, tmp_path)
    _set_guard(rpm=1000, burst=1000, ip_rpm=1000, ip_burst=1000,
               daily_requests=1000, daily_tokens=10**9)
    assert _chat(anon_client).status_code == 200

    b = usage_backend()
    assert b is not None
    owner = anon_client.cookies.get("civilqa_owner")
    assert owner
    assert b.usage_on(owner)["requests"] >= 1
    # /api/chat 的配额判定读的就是这个入口（guard_usage_on → 后端 → 共享库）
    assert guard_usage_on(owner)["requests"] >= 1
    # 镜像写：auth.db 的看板口径同步（未镜像则 /api/quality 显示 0）
    assert auth_store().usage_on(owner)["requests"] >= 1


def test_quota_shared_across_workers(monkeypatch, tmp_path, anon_client, index_ready):
    """配额跨实例共享：同一 owner 与同一共享库，第二个实例能看见第一个的用量。"""
    _use_env_backend(monkeypatch, tmp_path)
    _set_guard(rpm=1000, burst=1000, ip_rpm=1000, ip_burst=1000,
               daily_requests=1, daily_tokens=10**9)
    first = _chat(anon_client)
    assert first.status_code == 200, first.text
    r = _chat(anon_client)
    assert r.status_code == 429
    assert "额度" in r.json()["detail"]

    # 第二个进程视角：新建一个后端实例指向同一库，读到的就是共享用量
    owner = anon_client.cookies.get("civilqa_owner")
    assert owner
    other = SqliteUsageBackend(tmp_path / "guard_usage.db", mirror=False)
    assert other.usage_on(owner)["requests"] == 1


# ---------------- 6. 日配额时区口径 ----------------


def test_day_key_is_local_date(backend):
    """日配额按**本地时区**的自然日切分，与 app/guard/quota.py::today 同一口径。

    用当地 23:30 与次日 00:30 两个时刻钉住：若哪天有人把键改成 UTC，
    这两个时刻在 UTC+8 下会落到同一天/不同天，断言立刻红。
    """
    b = backend()
    late = time.mktime((2026, 12, 13, 23, 30, 0, 0, 0, -1))
    early = time.mktime((2026, 12, 14, 0, 30, 0, 0, 0, -1))
    assert today(late) == "2026-12-13"
    assert today(early) == "2026-12-14"

    b.bump("a_tz", requests=1, now=late)
    b.bump("a_tz", requests=1, now=early)
    assert b.usage_on("a_tz", day="2026-12-13") == {"requests": 1, "tokens": 0}
    assert b.usage_on("a_tz", day="2026-12-14") == {"requests": 1, "tokens": 0}
    # 默认日（不传 day）取「现在」的本地日期，与 quota.today() 一致
    assert b.usage_on("a_tz") == b.usage_on("a_tz", day=today())


def test_day_key_matches_quota_module(backend, monkeypatch):
    """后端 day 键与 app/guard/quota.today 逐字一致（同一函数，不是第二套口径）。"""
    import app.guard.persist as persist_module

    assert persist_module.today is today


# ---------------- 7. 内置降级器与 auth.db 的兼容 ----------------


def test_backend_mirror_writes_auth_db(backend, monkeypatch):
    """mirror=True 时旁路库与 auth.db 的当日用量保持同值（看板与降级读路径一致）。"""
    b = backend(mirror=True)
    auth_store().reset_usage()
    assert b.bump("a_mirror", requests=2, tokens=10) is True
    assert b.usage_on("a_mirror") == {"requests": 2, "tokens": 10}
    assert auth_store().usage_on("a_mirror") == {"requests": 2, "tokens": 10}
