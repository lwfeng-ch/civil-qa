"""三态熔断：closed → open → half_open → closed。

只包 LLM 调用，不包检索：检索失败已有自己的降级，混在一起会让状态机不可解释。
"""
from __future__ import annotations

import threading
import time

from ..chat.jobs import Cancelled

# 视为「服务不可用」的错误前缀。OpenAIDriver 对 HTTP 4xx/5xx 与重试耗尽
# 是**返回** Decision(valid=False)，不抛异常；只捕获异常会让 5xx 故障永不熔断。
_UNAVAILABLE_PREFIXES = ("模型调用失败", "HTTP ", "响应非 JSON")


class ServiceDegraded(RuntimeError):
    """模型服务被熔断，调用方应走降级回答。"""


class Breaker:
    def __init__(self, failures: int = 5, cooldown_s: float = 60.0) -> None:
        self.failures = max(1, int(failures))
        # 冷却时间只要求大于 0：测试需要用 0.05s 级别的短冷却验证半开恢复，
        # 硬性下限 1s 会让状态机无法在秒级内被验证。
        self.cooldown_s = max(1e-3, float(cooldown_s))
        self._state = "closed"
        self._fails = 0
        self._opened_at = 0.0
        self._probing = False
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def before(self) -> bool:
        """Return whether this particular call acquired the half-open probe."""
        with self._lock:
            now = time.time()
            if self._state == "closed":
                return False
            if self._state == "open":
                if now - self._opened_at < self.cooldown_s:
                    raise ServiceDegraded("模型服务连续失败，已暂停调用")
                self._state = "half_open"
            if self._probing:
                raise ServiceDegraded("模型服务恢复探测中")
            self._probing = True
            return True

    def abandon_probe(self) -> None:
        with self._lock:
            self._probing = False

    def record(self, ok: bool) -> None:
        with self._lock:
            self._probing = False
            if ok:
                self._fails = 0
                self._state = "closed"
                return
            self._fails += 1
            if self._state == "half_open" or self._fails >= self.failures:
                self._state = "open"
                self._opened_at = time.time()


class BreakerDriver:
    """包装 Driver，只拦 decide；异常原样抛给上层。"""

    def __init__(self, inner, breaker: Breaker) -> None:
        self.inner = inner
        self.breaker = breaker

    def decide(self, messages, runtime):
        probing = self.breaker.before()
        try:
            decision = self.inner.decide(messages, runtime)
        except Cancelled:
            if probing:
                self.breaker.abandon_probe()
            raise
        except Exception:
            self.breaker.record(False)
            raise
        # 驱动层把 5xx/超时/非 JSON 表达为「返回 valid=False + error 前缀」，
        # 这类结果必须计为失败，否则服务端故障永远不会打开熔断。
        err = str(getattr(decision, "error", "") or "")
        unavailable = (not getattr(decision, "valid", True)) and err.startswith(
            _UNAVAILABLE_PREFIXES
        )
        self.breaker.record(not unavailable)
        return decision
