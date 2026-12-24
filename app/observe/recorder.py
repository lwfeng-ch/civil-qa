"""外部接口调用记录器。

所有出网点只有两个：`OpenAIDriver.decide`（chat/completions）与
`NvidiaClient._post`（embeddings / reranking）。在收口处记录而不是在业务层记录，
好处是「新增一条业务分支」不会漏记，坏处是必须保证这里绝不抛异常——
它包裹的是 QA 主链路，记日志失败顶多丢一条观测，不能让用户看到 500。

没有活跃 trace 时（命令行 ingest、后台脚本）会自动起一条 `external` 独立 trace，
这样「所有外部调用都被记录」在进程级别成立，而不是只在 Web 请求内成立。
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from .context import ActiveTrace, Span, current_trace, pop_trace, push_trace, span
from .store import get_store, summarize_payload

CALL_TYPES = ("generation", "embedding", "rerank")


def extract_usage(body: Any) -> tuple[int, int]:
    """从响应体里取 token 用量，兼容 OpenAI 与 NVIDIA 两种命名。"""
    if not isinstance(body, dict):
        return 0, 0
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return 0, 0
    tin = usage.get("prompt_tokens") or usage.get("input_tokens") or 0
    tout = usage.get("completion_tokens") or usage.get("output_tokens") or 0
    try:
        return int(tin), int(tout)
    except (TypeError, ValueError):
        return 0, 0


@dataclass
class ExternalCall:
    span: Span
    trace: ActiveTrace | None
    kind: str
    done: bool = False
    ok: bool = True
    error: str = ""

    @property
    def enabled(self) -> bool:
        return self.span.enabled

    def respond(
        self,
        *,
        status_code: int | None = None,
        body: Any = None,
        usage: tuple[int, int] | None = None,
        error: str = "",
        meta: dict | None = None,
    ) -> None:
        if not self.enabled or self.done:
            return
        self.done = True
        ok = not error and (status_code is None or int(status_code) < 400)
        self.ok = ok
        self.error = error
        tin, tout = usage if usage is not None else extract_usage(body)
        # 向量响应只存摘要：原始 4096 维浮点单次就上 MB，且对排障无价值
        self.span.finish(
            status="ok" if ok else "error",
            error=error,
            response=summarize_payload(body, self.kind),
            status_code=status_code,
            input_tokens=tin,
            output_tokens=tout,
        )
        if meta:
            self.span.set_meta(**meta)
        if self.trace is not None and self.trace.enabled:
            try:
                self.trace.store.bump_trace(
                    self.trace.id,
                    tokens_in=tin,
                    tokens_out=tout,
                    external_calls=1,
                    errors=0 if ok else 1,
                )
            except Exception:  # noqa: BLE001
                pass

    def fail(self, err: BaseException | str) -> None:
        self.respond(error=f"{err}"[:800])


_NOOP_CALL = ExternalCall(Span(), None, "generation")


@contextmanager
def external_call(
    name: str,
    kind: str = "generation",
    *,
    provider: str = "",
    model: str = "",
    endpoint: str = "",
    method: str = "POST",
    request: Any = None,
    meta: dict | None = None,
):
    """记录一次外部接口调用。

    用法：
        with external_call("chat.completions", "generation", request=payload, model=...) as call:
            resp = client.post(...)
            call.respond(status_code=resp.status_code, body=resp.json())
    """
    from .context import is_private_evaluation

    store = None if is_private_evaluation() else get_store()
    if store is None:
        yield _NOOP_CALL
        return

    active = current_trace()
    own = False
    token = None
    if active is None:
        try:
            tid = store.start_trace(
                name=f"external:{kind}",
                kind="external",
                model=model,
                provider=provider,
                meta={"endpoint": endpoint, "standalone": True},
            )
        except Exception:  # noqa: BLE001
            yield _NOOP_CALL
            return
        active = ActiveTrace(id=tid, kind="external", store=store, started=time.time())
        token = push_trace(active)
        own = True

    call: ExternalCall | None = None
    try:
        with span(
            name,
            type=kind,
            request=request,
            provider=provider,
            model=model,
            endpoint=endpoint,
            method=method,
            meta=meta,
        ) as sp:
            call = ExternalCall(sp, active, kind)
            try:
                yield call
            finally:
                if not call.done:
                    call.respond(error="调用方未回填响应")
    finally:
        if own:
            if call is not None:
                active.finish(
                    status="ok" if call.ok else "error",
                    error=call.error,
                    meta={"standalone": True},
                )
            else:
                active.finish(status="error")
            if token is not None:
                pop_trace(token)
