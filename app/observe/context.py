"""trace / span 上下文：用 contextvars 传播，不污染业务函数签名。

为什么用 contextvar 而不是把 trace_id 一路传参：
  外部调用发生在 Driver / NvidiaClient 深处，逐层透传一个「只用于记日志」的参数，
  会把观测需求焊进业务接口。contextvar 在同步调用链里天然继承，
  QA 主链路一行不用改就能拿到当前 trace。

线程边界（例如 embedding 分批并发）不会自动继承 context，
此时 record 会退化为「独立 trace」，宁可多一条孤立记录，也不能丢调用。
"""
from __future__ import annotations

import contextvars
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from .store import ObsStore, get_store

_CURRENT: contextvars.ContextVar[Any] = contextvars.ContextVar("obs_current_trace", default=None)
_SPANS: contextvars.ContextVar[tuple] = contextvars.ContextVar("obs_span_stack", default=())


@dataclass
class ActiveTrace:
    id: str = ""
    kind: str = "qa"
    store: ObsStore | None = None
    started: float = 0.0
    session_id: str | None = None
    meta: dict = field(default_factory=dict)
    _closed: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.id) and self.store is not None

    def set_session(self, session_id: str | None) -> None:
        if not self.enabled or not session_id or self.session_id == session_id:
            return
        self.session_id = session_id
        try:
            self.store.update_trace(self.id, session_id=session_id)
        except Exception:  # noqa: BLE001
            pass

    def finish(self, result: Any = None, **fields: Any) -> None:
        if not self.enabled or self._closed:
            return
        self._closed = True
        payload = dict(fields)
        if result is not None:
            payload.setdefault("status", getattr(result, "status", "ok"))
            payload.setdefault("answer", getattr(result, "answer", ""))
            payload.setdefault("rounds", getattr(result, "rounds", 0))
            payload.setdefault("attempts", getattr(result, "attempts", 0))
            payload.setdefault("tokens", getattr(result, "tokens", 0))
            # 引用条数用数量而不是清单：清单在 span/答案里已完整可查，避免重复存储
            payload.setdefault("citations", len(getattr(result, "citations", []) or []))
            payload.setdefault("gate", getattr(result, "gate", "") or None)
            payload.setdefault("checks", getattr(result, "checks", []) or [])
            payload.setdefault("session_id", getattr(result, "session_id", "") or self.session_id)
        status = str(payload.pop("status", "ok") or "ok")
        try:
            self.store.finish_trace(self.id, status=status, **payload)
        except Exception:  # noqa: BLE001
            pass

    def fail(self, error: BaseException | str) -> None:
        self.finish(status="error", error=str(error)[:2000])

    def close(self) -> None:
        """兜底：调用方忘了 finish 时补一个状态，避免永远卡在 running。"""
        if self.enabled and not self._closed:
            self.finish(status="incomplete")


_NOOP_TRACE = ActiveTrace()
_PRIVATE_EVAL = contextvars.ContextVar('private_evaluation', default=False)


@contextmanager
def private_evaluation():
    """隔离工作台中的内容和外调，退出时恢复原观测上下文。"""
    token = _PRIVATE_EVAL.set(True)
    try:
        yield
    finally:
        _PRIVATE_EVAL.reset(token)


def is_private_evaluation() -> bool:
    return _PRIVATE_EVAL.get()


def current_trace() -> ActiveTrace | None:
    if is_private_evaluation():
        return None
    tr = _CURRENT.get()
    return tr if tr is not None and tr.enabled else None


def current_trace_id() -> str:
    tr = current_trace()
    return tr.id if tr else ""


def push_trace(active: ActiveTrace):
    """供记录器在没有活跃 trace 时临时挂一条独立 trace。"""
    return _CURRENT.set(active)


def pop_trace(token) -> None:
    try:
        _CURRENT.reset(token)
    except (ValueError, RuntimeError):  # pragma: no cover - token 跨上下文才会触发
        pass


@contextmanager
def trace(
    name: str,
    kind: str = "qa",
    *,
    session_id: str | None = None,
    question: str | None = None,
    model: str = "",
    provider: str = "",
    meta: dict | None = None,
    tags: dict | None = None,
):
    """开一次根 trace。观测不可用时退化为 no-op，调用方无需分支。"""
    store = None if is_private_evaluation() else get_store()
    if store is None:
        yield _NOOP_TRACE
        return

    try:
        tid = store.start_trace(
            name=name,
            kind=kind,
            session_id=session_id,
            question=question,
            model=model,
            provider=provider,
            meta=meta,
            tags=tags,
        )
    except Exception:  # noqa: BLE001
        yield _NOOP_TRACE
        return

    active = ActiveTrace(
        id=tid, kind=kind, store=store, started=time.time(), session_id=session_id, meta=meta or {}
    )
    token = _CURRENT.set(active)
    span_token = _SPANS.set(())
    try:
        yield active
    except BaseException as e:
        active.fail(e)
        raise
    finally:
        active.close()
        _SPANS.reset(span_token)
        _CURRENT.reset(token)


@dataclass
class Span:
    id: str = ""
    store: ObsStore | None = None
    trace_id: str = ""
    started: float = 0.0
    closed: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.id) and self.store is not None

    def set_usage(self, input_tokens: int = 0, output_tokens: int = 0) -> None:
        if not self.enabled:
            return
        try:
            self.store.update_span(
                self.id, input_tokens=int(input_tokens or 0), output_tokens=int(output_tokens or 0)
            )
        except Exception:  # noqa: BLE001
            pass

    def set_meta(self, **fields: Any) -> None:
        if not self.enabled:
            return
        try:
            self.store.update_span(self.id, **fields)
        except Exception:  # noqa: BLE001
            pass

    def finish(
        self,
        *,
        status: str = "ok",
        error: str = "",
        response: Any = None,
        status_code: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> None:
        """幂等收尾：先到者为准，避免异常路径被 finally 覆盖成 ok。"""
        if not self.enabled or self.closed:
            return
        self.closed = True
        try:
            self.store.finish_span(
                self.id,
                status=status,
                error=error,
                response=response,
                status_code=status_code,
                input_tokens=int(input_tokens or 0),
                output_tokens=int(output_tokens or 0),
            )
        except Exception:  # noqa: BLE001
            pass


_NOOP_SPAN = Span()


@contextmanager
def span(
    name: str,
    type: str = "span",
    *,
    request: Any = None,
    provider: str = "",
    model: str = "",
    endpoint: str = "",
    method: str = "",
    meta: dict | None = None,
):
    """在 trace 下开一个子 span。没有活跃 trace 时是纯 no-op。"""
    active = current_trace()
    if active is None:
        yield _NOOP_SPAN
        return

    stack = _SPANS.get()
    parent = stack[-1] if stack else None
    try:
        sid = active.store.start_span(
            active.id,
            name,
            type=type,
            parent_id=parent.id if parent else None,
            depth=len(stack),
            provider=provider,
            model=model,
            endpoint=endpoint,
            method=method,
            request=request,
            meta=meta,
        )
    except Exception:  # noqa: BLE001
        yield _NOOP_SPAN
        return

    sp = Span(id=sid, store=active.store, trace_id=active.id, started=time.time())
    token = _SPANS.set(stack + (sp,))
    try:
        yield sp
    except BaseException as e:
        sp.finish(status="error", error=f"{type(e).__name__}: {e}"[:2000])
        raise
    finally:
        sp.finish()
        _SPANS.reset(token)


def record_event(rec: dict) -> None:
    """把 Tracer 的事件同步进观测库（JSONL 仍是原始事实源）。"""
    active = current_trace()
    if active is None:
        return
    try:
        payload = {k: v for k, v in rec.items() if k not in {"ts", "session", "seq", "event"}}
        active.store.add_event(
            active.id,
            str(rec.get("event") or "event"),
            payload,
            ts=float(rec.get("ts") or 0.0),
            seq=int(rec.get("seq") or 0),
        )
    except Exception:  # noqa: BLE001
        pass
