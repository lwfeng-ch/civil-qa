# 企业级业务基座 P1 实施计划（修订版 v1.2）

> **For agentic workers:** 按 Task 顺序执行。禁止跳步、禁止 `git add -A`、禁止 `git commit`（工作区有并行会话的未提交改动）。
> 前置：P0 已完成（`docs/plans/2026-10-21-enterprise-baseline-p0.md`），1405 tests passed。
> 关联规格：`docs/specs/2026-10-21-enterprise-baseline.md`（FR-6 ~ FR-12）
> 校验报告（P0）：`docs/specs/2026-10-21-enterprise-baseline-review.md`
> 原 2527 行计划中的 Task 6/7 **不可直接执行**（基于旧 admin.py 结构），本文件为重写版。

**Goal:** 给 P0 的主体边界加上运营能力：限流配额、熔断降级、成本口径、质量看板、反馈闭环、评测门禁。

**Architecture:** 新增 `app/guard/`（令牌桶、日配额、熔断、成本）；`chat.py` 接入闸门与降级；新增 `app/api/quality.py`（只读观测库聚合）；反馈落在 `sessions.db`，端点分散在 `chat.py`（用户提交）与 `admin.py`（运营处理）；评测门禁是独立脚本。前端只加反馈按钮与质量卡。

**Tech Stack:** FastAPI · SQLite（WAL / 只读 URI）· 标准库 `threading`/`secrets`/`sqlite3`。**不新增依赖。**

---

## 执行前必读

1. **不得修改** `app/loop/`、`app/verify/`、`app/retrieval/` 内部逻辑。
2. **不得修改** `app/api/monitor.py`、`app/observe/` 内部；质量接口新建 `quality.py`，在 `server.py` 挂载。
3. P0 结构必须遵守：`app/api/runtime.py` 提供 `cfg()/retriever()/store()/make_engine()/sse()/run_lock`；`app/auth/deps.py` 提供 `auth_store()/require_owner/require_admin`。
4. 只 `git add` 本 Task 列出的文件；不 commit。
5. 测试离线：`CIVIL_QA_OFFLINE=1`；限流/熔断测试必须调用 `reset_guard()` 隔离状态。
6. 解释器：`D:/ProgramData/anaconda3/envs/civil-qa/python.exe`。

**统一命令**

```bash
cd /d/work/毕设
PY="D:/ProgramData/anaconda3/envs/civil-qa/python.exe"
$PY -m pytest -q
```

---

# 第一批（P1-A）：闸门、熔断、成本、质量

## Task 1: 配置段 + guard 基础件

**Files:**
- Modify: `app/config.py`
- Modify: `config.yaml`
- Create: `app/guard/__init__.py`
- Create: `app/guard/limiter.py`
- Create: `app/guard/quota.py`
- Create: `app/guard/breaker.py`
- Create: `app/guard/cost.py`
- Modify: `app/auth/store.py`（`usage_daily` 表 + 读写方法）
- Test: `tests/test_guard_core.py`

### 1.1 配置

`app/config.py` 新增两个 dataclass（放在 `AuthConfig` 之后）：

```python
@dataclass
class GuardConfig:
    enabled: bool = True
    rpm: int = 12                 # 每 owner 每分钟请求数
    burst: int = 4                # 每 owner 令牌桶容量
    ip_rpm: int = 30              # 每 IP 每分钟请求数（防换 Cookie 绕过）
    ip_burst: int = 10
    daily_requests: int = 200     # 每 owner 每日问答次数
    daily_tokens: int = 2_000_000 # 每 owner 每日 token 额度
    max_concurrency: int = 4      # 全局同时进行的问答数
    breaker_failures: int = 5
    breaker_cooldown_s: float = 60.0
    acquire_timeout_s: float = 2.0


@dataclass
class PricingConfig:
    input_per_1k: float = 0.0     # 元 / 千 input token，0 表示不计价
    output_per_1k: float = 0.0
    currency: str = "CNY"
```

`Config` 增加：

```python
    guard: GuardConfig = field(default_factory=GuardConfig)
    pricing: PricingConfig = field(default_factory=PricingConfig)
```

`load_config` 返回前追加：

```python
    guard_switch = os.getenv("CIVIL_QA_GUARD")
    if guard_switch is not None:
        cfg.guard.enabled = guard_switch.strip().lower() not in {"0", "false", "no", "off"}
    for env, attr, cast in (
        ("CIVIL_QA_GUARD_RPM", "rpm", int),
        ("CIVIL_QA_GUARD_BURST", "burst", int),
        ("CIVIL_QA_GUARD_DAILY_REQUESTS", "daily_requests", int),
        ("CIVIL_QA_GUARD_DAILY_TOKENS", "daily_tokens", int),
        ("CIVIL_QA_GUARD_CONCURRENCY", "max_concurrency", int),
    ):
        raw = os.getenv(env)
        if raw:
            try:
                setattr(cfg.guard, attr, cast(raw))
            except ValueError:
                pass
```

`config.yaml` 末尾追加：

```yaml
guard:
  enabled: true
  rpm: 12
  burst: 4
  ip_rpm: 30
  ip_burst: 10
  daily_requests: 200
  daily_tokens: 2000000
  max_concurrency: 4
  breaker_failures: 5
  breaker_cooldown_s: 60
  acquire_timeout_s: 2.0

pricing:
  input_per_1k: 0.0        # 元 / 千 input token；0 表示不计价
  output_per_1k: 0.0
  currency: CNY
```

### 1.2 令牌桶

`app/guard/limiter.py`：

```python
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
```

### 1.3 日配额

`app/guard/quota.py`：

```python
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
    """返回超限维度：requests / tokens / 空串表示未超。"""
    if int(usage.get("requests", 0)) >= cfg.daily_requests:
        return "daily_requests"
    if int(usage.get("tokens", 0)) >= cfg.daily_tokens:
        return "daily_tokens"
    return ""
```

### 1.4 熔断

`app/guard/breaker.py`：

```python
"""三态熔断：closed → open → half_open → closed。

只包 LLM 调用，不包检索：检索失败已有自己的降级，混在一起会让状态机不可解释。
"""
from __future__ import annotations

import threading
import time


class ServiceDegraded(RuntimeError):
    """模型服务被熔断，调用方应走降级回答。"""


class Breaker:
    def __init__(self, failures: int = 5, cooldown_s: float = 60.0) -> None:
        self.failures = max(1, int(failures))
        self.cooldown_s = max(1.0, float(cooldown_s))
        self._state = "closed"
        self._fails = 0
        self._opened_at = 0.0
        self._probing = False
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def before(self) -> None:
        with self._lock:
            now = time.time()
            if self._state == "closed":
                return
            if self._state == "open":
                if now - self._opened_at < self.cooldown_s:
                    raise ServiceDegraded("模型服务连续失败，已暂停调用")
                self._state = "half_open"
                self._probing = True
                return
            if self._probing:
                raise ServiceDegraded("模型服务恢复探测中")
            self._probing = True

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
        self.breaker.before()
        try:
            decision = self.inner.decide(messages, runtime)
        except Exception:
            self.breaker.record(False)
            raise
        self.breaker.record(True)
        return decision
```

### 1.5 成本

`app/guard/cost.py`：

```python
"""成本估算：只做乘法，不做单位猜测。

pricing 为 0 表示不计价，此时 cost 恒为 0，接口返回 priced=false。
"""
from __future__ import annotations

from ..config import PricingConfig


def estimate(tokens_in: int, tokens_out: int, pricing: PricingConfig) -> float:
    return round(
        max(0, tokens_in) * pricing.input_per_1k / 1000.0
        + max(0, tokens_out) * pricing.output_per_1k / 1000.0,
        6,
    )


def priced(pricing: PricingConfig) -> bool:
    return pricing.input_per_1k > 0 or pricing.output_per_1k > 0
```

### 1.6 单例与重置

`app/guard/__init__.py`：

```python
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
```

### 1.7 AuthStore 增加 usage_daily

`app/auth/store.py` 的 `SCHEMA` 追加：

```sql
CREATE TABLE IF NOT EXISTS usage_daily (
    owner_id TEXT NOT NULL,
    day TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (owner_id, day)
);
```

类中新增：

```python
    # ---------- usage ----------

    def bump_usage(
        self, owner_id: str, requests: int = 0, tokens: int = 0, day: str | None = None
    ) -> None:
        from ..guard.quota import today

        day = day or today()
        now = time.time()
        with closing(self._conn()) as conn:
            conn.execute(
                """INSERT INTO usage_daily(owner_id, day, requests, tokens, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(owner_id, day) DO UPDATE SET
                     requests = requests + excluded.requests,
                     tokens = tokens + excluded.tokens,
                     updated_at = excluded.updated_at""",
                (owner_id, day, int(requests), int(tokens), now),
            )
            conn.commit()

    def usage_on(self, owner_id: str, day: str | None = None) -> dict:
        from ..guard.quota import today

        day = day or today()
        with closing(self._conn()) as conn:
            row = conn.execute(
                "SELECT requests, tokens FROM usage_daily WHERE owner_id=? AND day=?",
                (owner_id, day),
            ).fetchone()
        return {"requests": int(row["requests"]), "tokens": int(row["tokens"])} if row else {
            "requests": 0,
            "tokens": 0,
        }
```

### 1.8 测试

`tests/test_guard_core.py`：

```python
import time

from app.config import GuardConfig, PricingConfig
from app.guard.breaker import Breaker, ServiceDegraded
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
    time.sleep(0.06)
    b.before()
    assert b.state == "half_open"
    b.record(True)
    assert b.state == "closed"


def test_breaker_half_open_failure_reopens():
    b = Breaker(failures=1, cooldown_s=0.01)
    b.before()
    b.record(False)
    time.sleep(0.02)
    b.before()
    b.record(False)
    assert b.state == "open"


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
```

### 1.9 验证

```bash
$PY -m pytest tests/test_guard_core.py -q
```
Expected: 10 passed

---

## Task 2: chat 接入闸门与降级

**Files:**
- Modify: `app/api/chat.py`
- Modify: `app/api/runtime.py`（`make_engine` 包装 BreakerDriver）
- Test: `tests/test_guard_api.py`

### 2.1 make_engine 包装熔断

`app/api/runtime.py` 的 `make_engine` 改为：

```python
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
        if c.guard.enabled:
            from ..guard import BreakerDriver, breaker

            driver = BreakerDriver(driver, breaker())
    return Engine(c, retriever=retriever(), driver=driver)
```

> 只包装真实模型：fake 模式用于测试与异常场景演示，不应被熔断影响。

### 2.2 chat.py 完整改造

关键点（按顺序）：

1. 新增导入：

```python
from ..auth.deps import auth_store, require_owner
from ..guard import ServiceDegraded, breaker, limiter, semaphore
from ..guard.quota import exceeded, retry_after_s
from ..loop.engine import RunResult
from ..observe.context import trace as observe_trace
from ..verify.verdict import Citation
from .runtime import cfg, make_engine, retriever, sse, store
```

2. 新增辅助：

```python
def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _quota_block(owner: str) -> tuple[str, int] | None:
    g = cfg().guard
    if not g.enabled:
        return None
    scope = exceeded(auth_store().usage_on(owner), g)
    if scope:
        return scope, retry_after_s()
    return None


def _rate_block(owner: str, ip: str) -> bool:
    g = cfg().guard
    if not g.enabled:
        return False
    ok, _scope = limiter().allow(owner, ip)
    return not ok


def _degraded(question: str, session_id: str) -> RunResult:
    """模型熔断时的降级回答：只给候选条文，不生成法律结论。"""
    hits = retriever().search(question, top_k=3)
    cits = [
        Citation(
            article_id=f"《{h.article.law_abbr}》#第{h.article.article_no}条",
            law=h.article.law,
            article_no=h.article.article_no,
            article_no_cn=h.article.article_no_cn,
            snippet=h.article.text[:120],
            context=h.article.text[:400],
        )
        for h in hits
    ]
    return RunResult(
        status="degraded",
        answer="模型服务暂时不可用，先为你列出可能相关的条文，请稍后重试或咨询律师。",
        citations=cits,
        rounds=0,
        tokens=0,
        gate="llm_breaker",
        gate_reason="模型连续失败，已熔断",
        session_id=session_id,
    )


def _degraded_traced(question: str, session_id: str) -> RunResult:
    c = cfg()
    with observe_trace(
        "qa.degraded", kind="chat", session_id=session_id, question=question,
        model=c.llm.model, provider=c.llm.provider,
    ) as active:
        res = _degraded(question, session_id)
        active.finish(res, gate="llm_breaker")
        res.trace_id = active.id
    return res
```

3. `chat`（非流式）改为：

```python
@router.post("/chat")
def chat(req: ChatReq, request: Request) -> dict:
    owner = require_owner(request)
    ip = _ip(request)
    if _rate_block(owner, ip):
        raise HTTPException(429, "请求过于频繁，请稍后再试", headers={"Retry-After": "20"})
    blocked = _quota_block(owner)
    if blocked:
        scope, wait = blocked
        raise HTTPException(
            429,
            f"今日额度已用完（{scope}），请明天再试",
            headers={"Retry-After": str(wait)},
        )

    g = cfg().guard
    question, pii_types = _mask(req.question)
    sid = _resolve_session(req.session_id, question, owner)
    history = _mask_history(store().history(sid, max_turns=5))
    store().append(sid, "user", question)
    if g.enabled:
        auth_store().bump_usage(owner, requests=1)

    sem = semaphore() if g.enabled else None
    if sem is not None and not sem.acquire(timeout=g.acquire_timeout_s):
        raise HTTPException(429, "系统繁忙，请稍后再试", headers={"Retry-After": "5"})
    try:
        try:
            res = make_engine(req.mode).run(question, session_id=sid, history=history)
        except ServiceDegraded:
            res = _degraded_traced(question, sid)
    finally:
        if sem is not None:
            sem.release()

    if g.enabled:
        auth_store().bump_usage(owner, tokens=res.tokens)
    answer, _ = _mask(res.answer)
    meta = _meta(res, pii_types)
    if res.status == "degraded":
        meta["degraded"] = True
    message_id = store().append(
        sid, "assistant", answer, [c.to_dict() for c in res.citations], meta
    )
    return {"session_id": sid, "message_id": message_id, "result": res.to_dict()}
```

4. `chat_stream`：

- 路由层做限流/配额检查；超限时返回一条 SSE 错误流（HTTP 200），否则 `EventSource` 只会显示「连接中断」：

```python
def _reject_stream(message: str, retry_after: int):
    def gen():
        yield sse({"type": "error", "code": "rate_limited", "message": message, "retry_after_s": retry_after})
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
```

- 函数体开头：

```python
    owner = require_owner(request)
    ip = _ip(request)
    if _rate_block(owner, ip):
        return _reject_stream("请求过于频繁，请稍后再试", 20)
    blocked = _quota_block(owner)
    if blocked:
        scope, wait = blocked
        return _reject_stream(f"今日额度已用完（{scope}），请明天再试", wait)
```

- 路由层继续原有逻辑（脱敏、建会话、写 user 消息），并在启动线程前计一次请求：

```python
    q_text, pii_types = _mask(question)
    sid = _resolve_session(session_id or None, q_text, owner)
    history = _mask_history(store().history(sid, max_turns=5))
    store().append(sid, "user", q_text)
    if cfg().guard.enabled:
        auth_store().bump_usage(owner, requests=1)
```

- `work()` 内：**信号量在 work 里 acquire、同一 finally release**（不能在路由层 acquire，客户端首包前断开会导致许可永久泄漏）：

```python
        def work() -> None:
            g = cfg().guard
            sem = semaphore() if g.enabled else None
            got = True
            if sem is not None:
                got = sem.acquire(timeout=g.acquire_timeout_s)
            if not got:
                q.put({"type": "error", "code": "busy", "message": "系统繁忙，请稍后再试"})
                q.put(None)
                return
            try:
                try:
                    res = make_engine(mode).run(q_text, session_id=sid, history=history, on_event=sink)
                except ServiceDegraded:
                    res = _degraded_traced(q_text, sid)
                if g.enabled:
                    auth_store().bump_usage(owner, tokens=res.tokens)
                answer, _ = _mask(res.answer)
                meta = _meta(res, pii_types)
                if res.status == "degraded":
                    meta["degraded"] = True
                message_id = store().append(
                    sid, "assistant", answer, [c.to_dict() for c in res.citations], meta
                )
                q.put({"type": "result", "data": {**res.to_dict(), "session_id": sid, "message_id": message_id}})
            except Exception as e:  # noqa: BLE001
                q.put({"type": "error", "message": str(e)})
            finally:
                if sem is not None:
                    sem.release()
                q.put(None)
```

- 路由层在启动线程前 `bump_usage(owner, requests=1)`（与流式一致）。

### 2.3 测试

`tests/test_guard_api.py`：

```python
import pytest

from app.api import runtime
from app.guard import reset_guard


@pytest.fixture(autouse=True)
def _clean_guard():
    reset_guard()
    yield
    reset_guard()


def _set_guard(**kw):
    for k, v in kw.items():
        setattr(runtime.cfg().guard, k, v)
    reset_guard()


def test_rate_limit_returns_429(anon_client):
    _set_guard(rpm=1, burst=1, ip_rpm=1000, ip_burst=1000, daily_requests=1000, daily_tokens=10**9)
    assert anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"}).status_code == 200
    r = anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"})
    assert r.status_code == 429
    assert "频繁" in r.json()["detail"]


def test_daily_quota_blocks(anon_client):
    _set_guard(rpm=1000, burst=1000, ip_rpm=1000, ip_burst=1000, daily_requests=1, daily_tokens=10**9)
    assert anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"}).status_code == 200
    r = anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"})
    assert r.status_code == 429
    assert "额度" in r.json()["detail"]


def test_stream_rate_limit_is_visible_in_sse(anon_client):
    _set_guard(rpm=1, burst=1, ip_rpm=1000, ip_burst=1000, daily_requests=1000, daily_tokens=10**9)
    anon_client.get("/api/chat/stream", params={"question": "定金与订金", "mode": "normal"})
    with anon_client.stream("GET", "/api/chat/stream", params={"question": "定金与订金", "mode": "normal"}) as r:
        body = "".join(chunk for chunk in r.iter_text())
    assert "rate_limited" in body


def test_degraded_when_breaker_open(anon_client):
    from app.guard import breaker

    _set_guard(rpm=1000, burst=1000, ip_rpm=1000, ip_burst=1000, daily_requests=1000, daily_tokens=10**9)
    b = breaker()
    for _ in range(5):
        b.before()
        b.record(False)
    r = anon_client.post("/api/chat", json={"question": "房东不退押金怎么办", "mode": "auto"})
    assert r.status_code == 200
    body = r.json()["result"]
    assert body["status"] == "degraded"
    assert body["gate"] == "llm_breaker"
    assert len(body["citations"]) >= 1


def test_guard_disabled_allows_everything(anon_client):
    _set_guard(enabled=False, rpm=1, burst=1, daily_requests=1)
    for _ in range(3):
        assert anon_client.post(
            "/api/chat", json={"question": "定金与订金", "mode": "normal"}
        ).status_code == 200
```

> `test_degraded_when_breaker_open` 用 `mode="auto"`：只有真实模型才会被 BreakerDriver 包装。测试环境 `CIVIL_QA_OFFLINE=1` 下 `build_driver` 返回什么需确认；若返回 FakeDriver（无网络），仍会被包装，熔断打开后抛 `ServiceDegraded`，符合预期。若 `build_driver` 在无 key 时直接抛错，改用 monkeypatch 把 `runtime.build_driver` 替换为返回 FakeDriver 的函数。

### 2.4 验证

```bash
$PY -m pytest tests/test_guard_api.py -q
$PY -m pytest tests/test_api.py tests/test_auth_api.py -q
```
Expected: 全绿

---

## Task 3: 质量看板与成本接口

**Files:**
- Create: `app/api/quality.py`
- Modify: `app/api/server.py`
- Test: `tests/test_quality_api.py`

### 3.1 quality.py

```python
"""质量与成本看板：只读观测库，不改观测层。

观测库不可用（未启用 / 文件不存在 / 被锁）时返回 available=false，而不是 500——
看板挂了不能把管理台带崩。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request

from ..auth.deps import auth_store, require_admin, require_owner
from .runtime import ROOT, cfg

router = APIRouter(prefix="/api", tags=["quality"])

_STATUSES = ("passed", "degraded", "give_up", "blocked", "error", "incomplete", "running")


def _obs_conn() -> sqlite3.Connection | None:
    if not cfg().observability.enabled:
        return None
    path = Path(cfg().observability.db_path)
    if not path.is_absolute():
        path = ROOT / path
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        return None


def _pct(values: list[int], p: float) -> int:
    if not values:
        return 0
    values = sorted(values)
    idx = min(len(values) - 1, max(0, int(round((len(values) - 1) * p))))
    return int(values[idx])


@router.get("/monitor/quality")
def quality(hours: float = Query(24, gt=0, le=720), _admin: dict = Depends(require_admin)) -> dict:
    conn = _obs_conn()
    if conn is None:
        return {"available": False, "window_hours": hours}
    since = __import__("time").time() - hours * 3600
    try:
        rows = conn.execute(
            "SELECT status, gate, latency_ms, rounds, attempts, tokens_in, tokens_out"
            " FROM obs_traces WHERE started_at >= ?",
            (since,),
        ).fetchall()
    except sqlite3.Error:
        return {"available": False, "window_hours": hours}
    finally:
        conn.close()

    total = len(rows)
    counts = {s: 0 for s in _STATUSES}
    gates: dict[str, int] = {}
    latencies: list[int] = []
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        if r["gate"]:
            gates[r["gate"]] = gates.get(r["gate"], 0) + 1
        latencies.append(int(r["latency_ms"] or 0))

    retries = sum(1 for r in rows if int(r["attempts"] or 0) > 0)
    return {
        "available": True,
        "window_hours": hours,
        "total": total,
        "status": counts,
        "refusal_rate": round(counts.get("give_up", 0) / total, 4) if total else 0.0,
        "degrade_rate": round(counts.get("degraded", 0) / total, 4) if total else 0.0,
        "retry_rate": round(retries / total, 4) if total else 0.0,
        "gate": gates,
        "latency_ms": {"p50": _pct(latencies, 0.5), "p95": _pct(latencies, 0.95)},
        "avg_rounds": round(sum(int(r["rounds"] or 0) for r in rows) / total, 2) if total else 0.0,
        "tokens": {
            "in": sum(int(r["tokens_in"] or 0) for r in rows),
            "out": sum(int(r["tokens_out"] or 0) for r in rows),
        },
    }


@router.get("/monitor/cost")
def cost(hours: float = Query(24, gt=0, le=720), _admin: dict = Depends(require_admin)) -> dict:
    from ..guard.cost import estimate, priced

    conn = _obs_conn()
    pricing = cfg().pricing
    if conn is None:
        return {"available": False, "window_hours": hours, "priced": priced(pricing), "currency": pricing.currency}
    since = __import__("time").time() - hours * 3600
    try:
        rows = conn.execute(
            """SELECT COALESCE(model,'') model, COALESCE(provider,'') provider,
                      SUM(tokens_in) tin, SUM(tokens_out) tout, COUNT(*) n
               FROM obs_traces WHERE started_at >= ?
               GROUP BY model, provider ORDER BY tin DESC""",
            (since,),
        ).fetchall()
    except sqlite3.Error:
        return {"available": False, "window_hours": hours, "priced": priced(pricing), "currency": pricing.currency}
    finally:
        conn.close()

    by_model = [
        {
            "model": r["model"],
            "provider": r["provider"],
            "calls": int(r["n"]),
            "tokens_in": int(r["tin"] or 0),
            "tokens_out": int(r["tout"] or 0),
            "cost": estimate(int(r["tin"] or 0), int(r["tout"] or 0), pricing),
        }
        for r in rows
    ]
    return {
        "available": True,
        "window_hours": hours,
        "priced": priced(pricing),
        "currency": pricing.currency,
        "total": round(sum(m["cost"] for m in by_model), 6),
        "by_model": by_model,
    }


@router.get("/usage")
def usage(request: Request, owner: str = Query("", description="管理员可查指定主体")) -> dict:
    """当前主体今日用量。管理员带 owner 参数可查他人。"""
    me = require_owner(request)
    user = getattr(request.state, "user", None)
    target = owner if owner and user and user.get("role") == "admin" else me
    from ..guard.quota import today

    data = auth_store().usage_on(target, today())
    data.update({"owner_id": target, "day": today(), "currency": cfg().pricing.currency})
    return data
```

> `/api/usage` 走 `require_owner`（匿名可用），管理员可查指定 owner。这是唯一一个「非 admin 也能访问、但可能读到他人数据」的端点，所以 `target` 只允许 admin 覆盖。

### 3.2 server.py 挂载

在 `from .public import router as public_router` 后加：

```python
from .quality import router as quality_router
```

在 `app.include_router(chat_router)` 后加：

```python
app.include_router(quality_router)
```

`/api/monitor/quality` 与 `/api/monitor/cost` 已自带 `require_admin` 依赖，不需要再挂 router 级依赖（避免与 monitor router 的依赖重复导致双查询）。

### 3.3 测试

`tests/test_quality_api.py`：

```python
import os
import sqlite3

from app.api import runtime
from app.observe import configure, disable


def test_quality_unavailable_when_obs_disabled(admin_client, monkeypatch):
    monkeypatch.setattr(runtime.cfg().observability, "enabled", False)
    r = admin_client.get("/api/monitor/quality")
    assert r.status_code == 200
    assert r.json()["available"] is False


def test_quality_counts(admin_client, tmp_path, monkeypatch):
    db = tmp_path / "obs.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE obs_traces (
            id TEXT PRIMARY KEY, name TEXT DEFAULT '', kind TEXT DEFAULT 'qa',
            status TEXT DEFAULT 'running', session_id TEXT, question TEXT, answer TEXT,
            model TEXT, provider TEXT, started_at REAL NOT NULL, ended_at REAL,
            latency_ms INTEGER DEFAULT 0, rounds INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
            tokens INTEGER DEFAULT 0, tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
            citations INTEGER DEFAULT 0, external_calls INTEGER DEFAULT 0, errors INTEGER DEFAULT 0,
            gate TEXT, error TEXT, checks TEXT, tags TEXT, meta TEXT
        );
        """
    )
    import time

    now = time.time()
    rows = [
        ("t1", "passed", None, 1000, 0, 100, 50),
        ("t2", "degraded", "llm_breaker", 3000, 1, 0, 0),
        ("t3", "give_up", "no_progress", 2000, 0, 200, 80),
    ]
    for tid, status, gate, lat, att, tin, tout in rows:
        conn.execute(
            "INSERT INTO obs_traces(id,status,gate,started_at,latency_ms,rounds,attempts,tokens_in,tokens_out)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, status, gate, now - 60, lat, 2, att, tin, tout),
        )
    conn.commit()
    conn.close()

    monkeypatch.setattr(runtime.cfg().observability, "enabled", True)
    monkeypatch.setattr(runtime.cfg().observability, "db_path", str(db))

    body = admin_client.get("/api/monitor/quality?hours=24").json()
    assert body["available"] is True
    assert body["total"] == 3
    assert body["status"]["passed"] == 1
    assert body["status"]["degraded"] == 1
    assert body["degrade_rate"] == 0.3333
    assert body["gate"]["llm_breaker"] == 1
    assert body["retry_rate"] == 0.3333
    assert body["latency_ms"]["p95"] >= body["latency_ms"]["p50"]


def test_cost_zero_when_unpriced(admin_client):
    body = admin_client.get("/api/monitor/cost").json()
    assert body["currency"] == "CNY"
    if body.get("available"):
        assert body["priced"] is False
        assert body["total"] == 0


def test_quality_requires_admin(anon_client):
    assert anon_client.get("/api/monitor/quality").status_code == 401
```

> 观测库在 conftest 里被 `CIVIL_QA_OBS=0` 关闭，`disable()` 后 `get_store()` 为 None；测试通过临时文件 + monkeypatch 配置验证聚合逻辑。注意 `quality` 使用 `cfg().observability`，`runtime.cfg()` 是同一个对象，monkeypatch 生效。

### 3.4 验证

```bash
$PY -m pytest tests/test_quality_api.py -q
$PY -m pytest -q
```
Expected: 全绿

---

# 第二批（P1-B）：反馈闭环、评测门禁、前端

## Task 4: 反馈闭环

**Files:**
- Modify: `app/chat/store.py`
- Create: `app/chat/feedback.py`
- Modify: `app/api/chat.py`（用户提交）
- Modify: `app/api/admin.py`（运营处理 + 导出）
- Test: `tests/test_feedback.py`

### 4.1 表

`app/chat/store.py` 的 `SCHEMA` 追加：

```sql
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
```

### 4.2 ChatStore 方法

```python
    def message_belongs(self, message_id: int, session_id: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id, role, content FROM messages WHERE id=? AND session_id=?",
                (message_id, session_id),
            ).fetchone()
        return dict(row) if row else None

    def add_feedback(
        self, *, session_id: str, message_id: int, owner_id: str,
        rating: int, reason: str = "", comment: str = "",
    ) -> int:
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO feedback(session_id, message_id, owner_id, rating, reason, comment, created_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(message_id, owner_id) DO UPDATE SET
                     rating=excluded.rating, reason=excluded.reason,
                     comment=excluded.comment, created_at=excluded.created_at""",
                (session_id, message_id, owner_id, int(rating), reason[:40], comment[:500], now),
            )
            row = conn.execute(
                "SELECT id FROM feedback WHERE message_id=? AND owner_id=?", (message_id, owner_id)
            ).fetchone()
            conn.commit()
            return int(row["id"])

    def list_feedback(self, status: str = "open", limit: int = 50) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM feedback WHERE status=? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def review_feedback(self, fid: int, status: str, reviewer: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE feedback SET status=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                (status, reviewer, time.time(), fid),
            )
            conn.commit()
            return cur.rowcount > 0

    def feedback_export(self, limit: int = 500) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT f.id, f.session_id, f.message_id, f.rating, f.reason, f.comment,
                          f.status, f.created_at, a.content AS answer,
                          (SELECT content FROM messages u
                            WHERE u.session_id=f.session_id AND u.id<f.message_id AND u.role='user'
                            ORDER BY u.id DESC LIMIT 1) AS question
                   FROM feedback f LEFT JOIN messages a ON a.id=f.message_id
                   WHERE f.status='accepted'
                   ORDER BY f.created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
```

### 4.3 端点

`app/api/chat.py` 追加：

```python
class FeedbackReq(BaseModel):
    session_id: str
    message_id: int
    rating: int
    reason: str = ""
    comment: str = ""


@router.post("/chat/feedback")
def submit_feedback(req: FeedbackReq, request: Request) -> dict:
    owner = require_owner(request)
    if req.rating not in (1, -1):
        raise HTTPException(400, "rating 只能是 1 或 -1")
    if not store().owns(req.session_id, owner):
        raise HTTPException(404, "会话不存在")
    msg = store().message_belongs(req.message_id, req.session_id)
    if not msg or msg["role"] != "assistant":
        raise HTTPException(404, "消息不存在")
    fid = store().add_feedback(
        session_id=req.session_id, message_id=req.message_id, owner_id=owner,
        rating=req.rating, reason=req.reason, comment=req.comment,
    )
    return {"id": fid, "ok": True}
```

`app/api/admin.py` 追加：

```python
class FeedbackReview(BaseModel):
    status: str


@router.get("/feedback")
def list_feedback(status: str = Query("open"), limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"items": _store().list_feedback(status, limit)}


# 必须定义在 /feedback/{fid} 之前：FastAPI 按注册顺序匹配，
# 否则 GET /feedback/export 会被当成 fid="export" 解析成 422。
@router.get("/feedback/export")
def export_feedback(limit: int = Query(500, ge=1, le=5000)) -> Response:
    rows = _store().feedback_export(limit)
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    return Response(content=body, media_type="application/x-ndjson")


@router.patch("/feedback/{fid}")
def review_feedback(fid: int, body: FeedbackReview, request: Request) -> dict:
    if body.status not in {"accepted", "rejected"}:
        raise HTTPException(400, "status 只能是 accepted 或 rejected")
    ok = _store().review_feedback(fid, body.status, f"u:{request.state.user['id']}")
    if not ok:
        raise HTTPException(404, "反馈不存在")
    auth_store().audit(
        "feedback.review", actor=f"u:{request.state.user['id']}", role=request.state.user["role"],
        target=str(fid), after=body.status, ip=request.client.host if request.client else "", result="ok",
    )
    return {"ok": True}
```

> `admin.py` 里 `_store` 不是别名；P0 后 admin.py 没有 store 实例。需要加 `from .runtime import store as _store`，并 `from fastapi import Response`。

### 4.4 测试

```python
def test_feedback_roundtrip(anon_client, admin_client):
    r = anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"})
    sid = r.json()["session_id"]
    mid = r.json()["message_id"]

    assert anon_client.post("/api/chat/feedback", json={
        "session_id": sid, "message_id": mid, "rating": 1
    }).status_code == 200

    items = admin_client.get("/api/feedback?status=open").json()["items"]
    assert any(i["message_id"] == mid for i in items)


def test_feedback_rejects_foreign_message(anon_client):
    from fastapi.testclient import TestClient
    from app.api.server import app

    r = anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"})
    stranger = TestClient(app)
    assert stranger.post("/api/chat/feedback", json={
        "session_id": r.json()["session_id"], "message_id": r.json()["message_id"], "rating": 1
    }).status_code == 404


def test_feedback_upsert_and_export(anon_client, admin_client):
    r = anon_client.post("/api/chat", json={"question": "定金与订金", "mode": "normal"})
    sid, mid = r.json()["session_id"], r.json()["message_id"]
    for rating in (1, -1):
        anon_client.post("/api/chat/feedback", json={
            "session_id": sid, "message_id": mid, "rating": rating, "reason": "wrong_article"
        })
    items = admin_client.get("/api/feedback?status=open").json()["items"]
    matched = [i for i in items if i["message_id"] == mid]
    assert len(matched) == 1 and matched[0]["rating"] == -1

    fid = matched[0]["id"]
    assert admin_client.patch(f"/api/feedback/{fid}", json={"status": "accepted"}).status_code == 200
    body = admin_client.get("/api/feedback/export").text
    assert str(mid) in body
```

## Task 5: 评测门禁

**Files:**
- Create: `scripts/eval_gate.py`
- Test: `tests/test_eval_gate.py`

`scripts/eval_gate.py`：

```python
"""评测回归门禁：fake 模式跑评测集，与基线比较完成率。

只做结构回归——真实模型指标受额度与网络影响，不能进 CI。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("CIVIL_QA_OFFLINE", "1")
os.environ.setdefault("CIVIL_QA_OBS", "0")

from app.config import load_config  # noqa: E402
from app.eval import run_eval  # noqa: E402

BASELINE = ROOT / "data" / "eval" / "baseline.json"
TOLERANCE = 0.05


def main() -> int:
    summary = run_eval(load_config(), mode="normal")["summary"]
    rate = float(summary.get("completion_rate", 0.0))
    if not BASELINE.exists():
        BASELINE.write_text(
            json.dumps(
                {
                    "completion_rate": rate,
                    "citation_recall": summary.get("citation_recall"),
                    "refusal_accuracy": summary.get("refusal_accuracy"),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"已生成基线 completion_rate={rate:.4f}，请提交 {BASELINE}")
        return 0

    base = float(json.loads(BASELINE.read_text(encoding="utf-8")).get("completion_rate", 0.0))
    if rate < base - TOLERANCE:
        print(f"回归失败：completion_rate {rate:.4f} < 基线 {base:.4f} - {TOLERANCE}")
        return 1
    print(f"通过：completion_rate {rate:.4f}（基线 {base:.4f}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

`tests/test_eval_gate.py`：

```python
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_gate_generates_baseline_then_passes(tmp_path):
    baseline = ROOT / "data" / "eval" / "baseline.json"
    backup = baseline.read_bytes() if baseline.exists() else None
    try:
        if baseline.exists():
            baseline.unlink()
        r1 = subprocess.run([sys.executable, "scripts/eval_gate.py"], cwd=ROOT, capture_output=True, text=True)
        assert r1.returncode == 0, r1.stdout + r1.stderr
        assert baseline.exists()
        r2 = subprocess.run([sys.executable, "scripts/eval_gate.py"], cwd=ROOT, capture_output=True, text=True)
        assert r2.returncode == 0, r2.stdout + r2.stderr
    finally:
        if backup is not None:
            baseline.write_bytes(backup)
        elif baseline.exists():
            baseline.unlink()


def test_gate_fails_when_baseline_too_high(tmp_path):
    baseline = ROOT / "data" / "eval" / "baseline.json"
    backup = baseline.read_bytes() if baseline.exists() else None
    try:
        baseline.write_text(json.dumps({"completion_rate": 0.99}), encoding="utf-8")
        r = subprocess.run([sys.executable, "scripts/eval_gate.py"], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 1
        assert "回归失败" in r.stdout
    finally:
        if backup is not None:
            baseline.write_bytes(backup)
```

## Task 6: 前端反馈与质量卡

**Files:**
- Modify: `web/src/api.js`
- Modify: `web/src/views/Chat.vue`
- Modify: `web/src/views/Dashboard.vue`

### 6.1 api.js

`api` 对象追加：

```js
  feedback: (payload) => req('/chat/feedback', { method: 'POST', body: JSON.stringify(payload) }),
  feedbackList: (status = 'open') => req(`/feedback?status=${status}`),
  reviewFeedback: (id, status) => req(`/feedback/${id}`, { method: 'PATCH', body: JSON.stringify({ status }) }),
  usage: () => req('/usage'),
```

`monitor` 对象追加：

```js
  quality: (hours = 24) => req(`/monitor/quality?hours=${hours}`),
  cost: (hours = 24) => req(`/monitor/cost?hours=${hours}`),
```

### 6.2 Chat.vue

- assistant 消息底部加👍/👎；点踩展开原因选择（`wrong_article` / `wrong_conclusion` / `missing_info` / `too_long` / `other`）
- 提交前判断 `msg.message_id`（流式 result 与 `chatSession` 恢复都带该字段）
- 提交后把按钮置为已反馈状态，失败时显示「反馈失败」
- 不阻塞问答，不改变流式逻辑

### 6.3 Dashboard.vue

新增「质量与成本」卡片，数据来自 `monitor.quality(24)` 与 `monitor.cost(24)`：

- 降级率、拒答率、重试率、P50/P95、平均轮数
- 今日调用量（`api.usage()`）、token 用量、估算成本（`priced=false` 时显示「未配置单价」）
- 观测库不可用（`available=false`）时显示占位文案，不报错

### 6.4 构建

```bash
python scripts/build_web.py
```

---

## 验收清单

| 项 | 通过标准 |
|---|---|
| 单元测试 | `pytest -q` 全绿，新增用例覆盖 limiter/quota/breaker/cost/quality/feedback/gate |
| 限流 | 超出 `rpm` 返回 429；换 Cookie 仍被 IP 维度拦住 |
| 配额 | 超出 `daily_requests` 返回 429 且 detail 含「额度」 |
| 并发闸门 | 信号量在 SSE 工作线程内 acquire/release，客户端首包前断开不泄漏 |
| 熔断 | 连续 5 次失败后返回 `status=degraded` + 候选条文，且质量看板 `degrade_rate` 非 0 |
| 成本 | 单价为 0 时 `total=0` 且 `priced=false`；设置单价后按 in/out 分别计价 |
| 质量看板 | 观测库关闭时 `available=false`，不 500 |
| 反馈 | 只能对自己会话的 assistant 消息提交；重复提交 upsert；accepted 后可导出 JSONL |
| 门禁 | 无基线生成并 exit 0；基线过高 exit 1 |
| 前端 | 构建成功；点踩后管理端可查；质量卡在观测关闭时降级显示 |

---

## 已知取舍（写进论文）

1. **限流是进程内单实例**：多 worker / 多实例下各算各的，需要换 Redis 令牌桶。当前部署是单进程，够用。
2. **配额按 owner 计**：匿名 owner 可清理 Cookie 重置额度，所以叠加了 IP 维度；但 NAT 后的多用户会共享 IP 桶，阈值必须按实际出口 IP 调整。
3. **熔断只包 LLM**：检索失败有自己的 `_vector_down` 降级，混在一起会让状态机不可解释。
4. **降级回答不生成法律结论**：只给候选条文 + 提示咨询律师。宁可少说，不可说错。
5. **成本是估算**：`RunResult.tokens` 不分 in/out，按 `usage_daily` 反推时用加权单价；看板里的 by_model 才是精确口径。
