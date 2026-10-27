"""运营闸门：限流、配额、熔断、成本。

全部是进程内单例，多实例部署时需换成 Redis（见 README 的「未做」清单）。
"""
from __future__ import annotations

import threading

from ..config import GuardConfig
from .breaker import Breaker, BreakerDriver, ServiceDegraded
from .limiter import Limiter

_limiter: Limiter | None = None
_breaker: Breaker | None = None
_sem: threading.BoundedSemaphore | None = None
_guard_lock = threading.Lock()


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


__all__ = [
    "Breaker",
    "BreakerDriver",
    "Limiter",
    "ServiceDegraded",
    "breaker",
    "configure",
    "limiter",
    "reset_guard",
    "semaphore",
]
