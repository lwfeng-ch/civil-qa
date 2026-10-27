"""日配额：请求数与 token 数双阈值。计数存 auth.db 的 usage_daily。"""
from __future__ import annotations

import time

from ..config import GuardConfig


def today(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now if now is not None else time.time()))


def retry_after_s(now: float | None = None) -> int:
    now = now if now is not None else time.time()
    lt = time.localtime(now)
    tomorrow = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 0, 0, 0, 0, 0, -1))
    return max(1, int(tomorrow - now))


def exceeded(usage: dict, cfg: GuardConfig) -> str:
    """返回超限维度：daily_requests / daily_tokens / 空串表示未超。"""
    if int(usage.get("requests", 0)) >= cfg.daily_requests:
        return "daily_requests"
    if int(usage.get("tokens", 0)) >= cfg.daily_tokens:
        return "daily_tokens"
    return ""
