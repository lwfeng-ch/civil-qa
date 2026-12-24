"""问答候选的请求内快照。检索器和客户端可跨会话复用，不在其上保存本轮数据。"""

import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

_ENV = "CIVIL_QA_CONSULTATION"
_RULE_ENV = "CIVIL_QA_LEGAL_RULES"
_FEATURES = frozenset({"evidence", "deadline", "facts", "plan"})


def features(value: str | None) -> frozenset[str]:
    parts = [part.strip() for part in (value or "").split(",")]
    if parts == ["all"]:
        return _FEATURES
    selected = frozenset(parts)
    return selected if len(parts) == len(selected) and selected <= _FEATURES else frozenset()


@dataclass
class Context:
    features: frozenset[str]
    user_turns: tuple[str, ...]
    deadline_ts: float = 0.0
    rankings: list[list[str]] = field(default_factory=list)
    trial: bool = False


_current: ContextVar[Context | None] = ContextVar("consultation", default=None)


def current() -> Context | None:
    return _current.get()


def enabled(name: str) -> bool:
    ctx = current()
    return name in (ctx.features if ctx is not None else features(os.getenv(_ENV)))


def trial_enabled() -> bool:
    ctx = current()
    return ctx.trial if ctx is not None else os.getenv(_RULE_ENV) == "trial"


def user_turns(question: str) -> tuple[str, ...]:
    ctx = current()
    return ctx.user_turns if ctx is not None else (question,)


def deadline() -> float:
    ctx = current()
    return ctx.deadline_ts if ctx is not None and "deadline" in ctx.features else 0.0


def start_budget(limit: float) -> None:
    ctx = current()
    if ctx is not None and "deadline" in ctx.features:
        ctx.deadline_ts = min(ctx.deadline_ts or limit, limit)


def earlier_deadline(limit: float) -> float:
    active = deadline()
    return min(active, limit) if active and limit else active or limit


def expired() -> bool:
    limit = deadline()
    return bool(limit and time.time() >= limit)


def bounded(seconds: float, limit: float = 0.0) -> float:
    """发送、等待前重算，不能把零余量交给按缺省值解释零的客户端。"""
    limit = limit or deadline()
    if not limit:
        return seconds
    remaining = limit - time.time()
    if remaining <= 0:
        raise TimeoutError("deadline_exceeded: 总耗时超过 wall_time 上限")
    return min(seconds, remaining)


def post_timeout(upper: float, limit: float = 0.0) -> dict[str, float]:
    # 客户端初始化和取请求头也消耗时间，最后一步才计算本次发送的上限。
    limit = earlier_deadline(limit)
    if not limit or not enabled("deadline"):
        return {}
    return {"timeout": bounded(upper, limit)}


_PROCESS_PREFIXES = (
    "［检索结果］", "［验收反馈］", "［系统提示］", "［协议纠偏］", "［动作被拒］", "［格式错误］",
    "［强制作答］", "［流程约束］", "［交卷依据分配］", "［末轮补齐］", "［升级提示］", "［修复指令］", "［冲突裁决］",
)


def is_process_message(text: str) -> bool:
    return text.lstrip().startswith(_PROCESS_PREFIXES)


def context(question: str, history: list[dict] | None = None, deadline_ts: float = 0.0):
    selected = features(os.getenv(_ENV))
    trial = os.getenv(_RULE_ENV) == "trial"
    # 只在入口截取，后续提示、检索反馈与修订消息也使用 user 角色。
    turns = tuple(
        h["content"] for h in (history or ())
        if h.get("role") == "user" and isinstance(h.get("content"), str)
        and not is_process_message(h["content"])
    ) if selected or trial else ()
    return _scope(Context(selected, (*turns, question), earlier_deadline(deadline_ts), trial=trial))


def worker_budget(limit: float):
    # 向量批线程不应继承用户原文、排名或其他请求开关。
    return _scope(Context(frozenset({"deadline"}), (), limit))


@contextmanager
def _scope(ctx: Context):
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)
