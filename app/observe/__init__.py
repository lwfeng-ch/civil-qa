"""可观测层：调用链路、外部接口 IO、指标聚合。

三个概念与 Langfuse / LangSmith 对齐：
  trace  一次完整请求（一个问题的一次作答、一次 ingest、一次外部调用）
  span   请求内部的一步（检索、LLM 生成、embedding、精排）
  event  编排层的离散事件（决策、验收、门控），来自原有 JSONL 轨迹的双写

设计原则：观测是旁路。任何写入失败都降级为 no-op，绝不改变 QA 主链路的返回结果。
"""
from __future__ import annotations

from .context import (
    ActiveTrace,
    Span,
    current_trace,
    current_trace_id,
    record_event,
    span,
    trace,
)
from .recorder import CALL_TYPES, extract_usage, external_call
from .store import (
    SCHEMA_VERSION,
    ObsStore,
    configure,
    disable,
    get_store,
    redact,
    summarize_payload,
)

__all__ = [
    "SCHEMA_VERSION",
    "ObsStore",
    "ActiveTrace",
    "Span",
    "CALL_TYPES",
    "configure",
    "disable",
    "get_store",
    "current_trace",
    "current_trace_id",
    "record_event",
    "span",
    "trace",
    "external_call",
    "extract_usage",
    "redact",
    "summarize_payload",
]
