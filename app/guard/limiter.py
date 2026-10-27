"""令牌桶限流：owner 与 IP 双维度。

只按 owner 计数会被绕过——匿名 owner 是服务端即时签发的，删 Cookie 就是新身份。
所以每个请求必须同时通过 owner 桶与 IP 桶。
"""
from __future__ import annotations

import threading
import time


class TokenBucket:
    __slots__ = ("capacity", "rate", "tokens", "updated")

    def __init__(self, capacity: int, rate_per_s: float, now: float | None = None) -> None:
        self.capacity = max(1, int(capacity))
        self.rate = max(1e-6, float(rate_per_s))
        self.tokens = float(self.capacity)
        self.updated = now if now is not None else time.time()

    def take(self, now: float | None = None) -> bool:
        now = now if now is not None else time.time()
        elapsed = max(0.0, now - self.updated)
        self.updated = now
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


class Limiter:
    def __init__(self, rpm: int, burst: int, ip_rpm: int, ip_burst: int) -> None:
        self.owner_rpm = max(1, rpm)
        self.owner_burst = max(1, burst)
        self.ip_rpm = max(1, ip_rpm)
        self.ip_burst = max(1, ip_burst)
        self._buckets: dict[str, TokenBucket] = {}
        self._lock = threading.Lock()

    def _take(self, key: str, rpm: int, burst: int, now: float) -> bool:
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = TokenBucket(burst, rpm / 60.0, now)
            self._buckets[key] = bucket
        return bucket.take(now)

    def allow(self, owner_id: str, ip: str, now: float | None = None) -> tuple[bool, str]:
        """返回 (是否放行, 超限维度)。两个桶都要通过。"""
        now = now if now is not None else time.time()
        with self._lock:
            if len(self._buckets) > 20000:
                self._prune(now)
            if not self._take(f"owner:{owner_id}", self.owner_rpm, self.owner_burst, now):
                return False, "owner"
            if not self._take(f"ip:{ip}", self.ip_rpm, self.ip_burst, now):
                return False, "ip"
            return True, ""

    def _prune(self, now: float) -> None:
        """桶字典不能无限增长：只保留仍可能被限流的（令牌未满）。"""
        stale = [
            k for k, b in self._buckets.items()
            if b.tokens >= b.capacity and now - b.updated > 300
        ]
        for k in stale:
            self._buckets.pop(k, None)
        if len(self._buckets) > 20000:
            self._buckets.clear()
