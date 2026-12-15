"""运营闸门：限流、配额、熔断、成本。

默认全部是进程内单例（多 worker 各算各的）。跨进程共享是一个**可选**后端：
设 `CIVIL_QA_GUARD_BACKEND=sqlite` 才启用 app/guard/persist.py（WAL SQLite 旁路库），
未设/空/`memory` 时该模块**根本不会被 import**，行为与引入后端之前逐位一致。

为什么不做成默认开：持久化后端多一次磁盘写与锁竞争，且它修的是「限流桶」这一处
进程内缺口（日用量本来就落在 auth.db 的 usage_daily、跨进程共享，见 persist.py 的
现状校准段），属于部署形态相关的取舍，不该改变单机部署的默认路径。
"""
from __future__ import annotations

import importlib
import logging
import os
import sys
import threading
import time
from types import ModuleType

from ..config import GuardConfig
from .breaker import Breaker, BreakerDriver, ServiceDegraded
from .limiter import Limiter

# 开关只认这一条 env。取值解释放在 backend_configured()，关态不 import persist。
BACKEND_ENV = "CIVIL_QA_GUARD_BACKEND"
_SQLITE = "sqlite"
_MEMORY_ALIASES = frozenset({"", "memory", "off", "0", "none", "false", "disabled"})
# 后端启动自检失败后，这个时间点之前不再尝试（避免每个请求都去撞一个坏掉的库）。
_BACKEND_RETRY_COOLDOWN_S = 30.0
_backend_retry_at = 0.0
_warned_values: set[str] = set()
_warn_lock = threading.Lock()

_limiter: Limiter | None = None
_breaker: Breaker | None = None
_sem: threading.BoundedSemaphore | None = None
_guard_lock = threading.Lock()


def backend_configured() -> bool:
    """持久化后端是否开启。关态是默认，且不触发 persist 的 import。"""
    raw = (os.getenv(BACKEND_ENV) or "").strip().lower()
    if raw in _MEMORY_ALIASES:
        return False
    if raw == _SQLITE:
        return True
    # 不认识的取值不静默当成「已开」：静默回退会让部署方误以为持久化已生效。
    with _warn_lock:
        first = raw not in _warned_values
        _warned_values.add(raw)
    if first:
        logging.getLogger(__name__).warning(
            "%s=%r 不是已知后端，回退进程内实现（可选值：sqlite / memory）", BACKEND_ENV, raw
        )
    return False

def _persist_module() -> ModuleType:
    """按 sys.modules 取 persist 模块：关态从不调用，开态也只 import 一次。

    不用 `from . import persist`：那条路径优先读包属性，若有人（测试）把
    sys.modules 里的条目摘掉，包属性仍指向旧模块对象，会拿到陈旧的单例
    和旧的库路径。importlib 以 sys.modules 为准，摘掉就真的重新导入。
    """
    name = f"{__name__}.persist"
    module = sys.modules.get(name)
    if module is None:
        module = importlib.import_module(".persist", __name__)
    return module


def usage_backend():
    """当前生效的持久化后端；未开启或启动自检失败返回 None（调用方走原路径）。"""
    global _backend_retry_at
    if not backend_configured():
        return None
    now = time.time()
    if now < _backend_retry_at:
        return None
    persist = _persist_module()
    backend = persist.get_backend()
    if not backend.startup_probe():
        _backend_retry_at = now + _BACKEND_RETRY_COOLDOWN_S
        persist.reset_backend()
        return None
    return backend


def reset_usage_backend() -> None:
    """丢弃后端单例并清掉冷却；测试改 env/库路径后必须调用。"""
    global _backend_retry_at
    _backend_retry_at = 0.0
    module = sys.modules.get(f"{__name__}.persist")
    if module is not None:
        module.reset_backend()


def guard_allow(owner_id: str, ip: str, guard_cfg: GuardConfig,
                now: float | None = None) -> tuple[bool, str]:
    """限流判定入口：后端开启走跨进程桶，否则/降级回退进程内 Limiter（原路径）。"""
    backend = usage_backend()
    if backend is not None:
        return backend.allow(owner_id, ip, guard_cfg, now)
    return limiter().allow(owner_id, ip, now)


def guard_usage_on(owner_id: str, day: str | None = None) -> dict:
    """当日用量读取入口：后端开启读共享库，否则读 auth.db（原路径）。"""
    backend = usage_backend()
    if backend is not None:
        return backend.usage_on(owner_id, day)
    from ..auth.deps import auth_store

    return auth_store().usage_on(owner_id, day)


def configure(cfg: GuardConfig) -> None:
    """按配置重建全部闸门；配置变更后调用。"""
    global _limiter, _breaker, _sem
    with _guard_lock:
        _limiter = Limiter(cfg.rpm, cfg.burst, cfg.ip_rpm, cfg.ip_burst)
        _breaker = Breaker(cfg.breaker_failures, cfg.breaker_cooldown_s)
        _sem = threading.BoundedSemaphore(max(1, cfg.max_concurrency))


def limiter() -> Limiter:
    from ..api.runtime import cfg as _cfg

    if _limiter is None:
        configure(_cfg().guard)
    assert _limiter is not None
    return _limiter


def breaker() -> Breaker:
    from ..api.runtime import cfg as _cfg

    if _breaker is None:
        configure(_cfg().guard)
    assert _breaker is not None
    return _breaker


def semaphore() -> threading.BoundedSemaphore:
    from ..api.runtime import cfg as _cfg

    if _sem is None:
        configure(_cfg().guard)
    assert _sem is not None
    return _sem


def reset_guard() -> None:
    global _limiter, _breaker, _sem
    with _guard_lock:
        _limiter = None
        _breaker = None
        _sem = None
    reset_usage_backend()


__all__ = [
    "BACKEND_ENV",
    "Breaker",
    "BreakerDriver",
    "Limiter",
    "ServiceDegraded",
    "backend_configured",
    "breaker",
    "configure",
    "guard_allow",
    "guard_usage_on",
    "limiter",
    "reset_guard",
    "reset_usage_backend",
    "semaphore",
    "usage_backend",
]
