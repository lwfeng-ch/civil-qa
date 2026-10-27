import time

import pytest

from app.config import GuardConfig, PricingConfig
from app.guard.breaker import Breaker, BreakerDriver, ServiceDegraded
from app.guard.cost import estimate, priced
from app.guard.limiter import Limiter
from app.guard.quota import exceeded, retry_after_s, today


def test_bucket_allows_burst_then_blocks():
    lim = Limiter(rpm=12, burst=4, ip_rpm=100, ip_burst=100)
    now = 1000.0
    assert all(lim.allow("a", "1.1.1.1", now + i * 0.001)[0] for i in range(4))
    assert lim.allow("a", "1.1.1.1", now + 0.01)[0] is False


def test_bucket_refills():
    lim = Limiter(rpm=60, burst=1, ip_rpm=100, ip_burst=100)
    assert lim.allow("a", "1.1.1.1", 0.0)[0] is True
    assert lim.allow("a", "1.1.1.1", 0.1)[0] is False
    assert lim.allow("a", "1.1.1.1", 1.1)[0] is True


def test_ip_bucket_stops_cookie_rotation():
    lim = Limiter(rpm=100, burst=100, ip_rpm=2, ip_burst=2)
    assert lim.allow("a_1", "9.9.9.9", 0.0)[0] is True
    assert lim.allow("a_2", "9.9.9.9", 0.0)[0] is True
    ok, scope = lim.allow("a_3", "9.9.9.9", 0.0)
    assert ok is False and scope == "ip"


def test_owner_and_ip_are_independent():
    lim = Limiter(rpm=2, burst=2, ip_rpm=100, ip_burst=100)
    assert lim.allow("a", "1.1.1.1", 0.0)[0]
    assert lim.allow("a", "1.1.1.1", 0.0)[0]
    assert lim.allow("b", "1.1.1.1", 0.0)[0]


def test_quota_thresholds():
    cfg = GuardConfig(daily_requests=2, daily_tokens=100)
    assert exceeded({"requests": 1, "tokens": 0}, cfg) == ""
    assert exceeded({"requests": 2, "tokens": 0}, cfg) == "daily_requests"
    assert exceeded({"requests": 0, "tokens": 100}, cfg) == "daily_tokens"


def test_retry_after_is_positive_and_within_a_day():
    assert 1 <= retry_after_s() <= 86400
    assert len(today()) == 10


def test_breaker_opens_after_failures_and_recovers():
    b = Breaker(failures=3, cooldown_s=0.05)
    for _ in range(3):
        b.before()
        b.record(False)
    assert b.state == "open"
    try:
        b.before()
        assert False, "open 状态应抛 ServiceDegraded"
    except ServiceDegraded:
        pass
    time.sleep(0.05)
    b.before()
    assert b.state == "half_open"
    b.record(True)
    assert b.state == "closed"


def test_breaker_half_open_failure_reopens():
    b = Breaker(failures=1, cooldown_s=0.02)
    b.before()
    b.record(False)
    time.sleep(0.05)
    b.before()
    b.record(False)
    assert b.state == "open"


class _Decision:
    """只带熔断判定关心的两个字段，避免依赖 loop 层的 Decision。"""

    def __init__(self, valid: bool = True, error: str = "") -> None:
        self.valid = valid
        self.error = error


class _Driver:
    def __init__(self, decision: _Decision) -> None:
        self.decision = decision
        self.calls = 0

    def decide(self, messages, runtime):
        self.calls += 1
        return self.decision


def test_breaker_driver_counts_returned_outage_but_not_protocol_error():
    """驱动层用「返回 valid=False」表达 HTTP 5xx，这类结果必须能熔断；
    而非 JSON 输出是模型不守协议，不算服务不可用。"""
    b = Breaker(failures=2, cooldown_s=60)
    d = BreakerDriver(_Driver(_Decision(valid=False, error="HTTP 503: upstream busy")), b)
    d.decide([], None)
    d.decide([], None)
    assert b.state == "open"
    with pytest.raises(ServiceDegraded):
        d.decide([], None)

    ok = Breaker(failures=2, cooldown_s=60)
    BreakerDriver(_Driver(_Decision(valid=False, error="非 JSON 输出")), ok).decide([], None)
    BreakerDriver(_Driver(_Decision(valid=False, error="非 JSON 输出")), ok).decide([], None)
    assert ok.state == "closed"


def test_cost_and_priced():
    p = PricingConfig(input_per_1k=0.001, output_per_1k=0.002)
    assert estimate(1000, 0, p) == 0.001
    assert estimate(0, 500, p) == 0.001
    assert estimate(-5, 0, p) == 0.0
    assert priced(p) is True
    assert priced(PricingConfig()) is False


def test_usage_daily_upsert(tmp_path):
    from app.auth.store import AuthStore

    s = AuthStore(tmp_path / "auth.db")
    s.bump_usage("a_1", requests=1, tokens=10)
    s.bump_usage("a_1", requests=1, tokens=5)
    assert s.usage_on("a_1") == {"requests": 2, "tokens": 15}
    assert s.usage_on("a_2") == {"requests": 0, "tokens": 0}
    s.reset_usage("a_1")
    assert s.usage_on("a_1") == {"requests": 0, "tokens": 0}
