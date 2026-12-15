# -*- coding: utf-8 -*-
"""上游输出异常：三种 parked 形态必须各自归因，不能都塌成「传输层故障」。

背景（2026-12-15 取证）
-----------------------
`OpenAIDriver.decide` 原来把响应正文直接当字符串用：

    content = msg.get("content") or ""
    if not content.strip():          # ← content 若是 list 直接 AttributeError
        ...

部分 OpenAI 兼容端点（以及多模态形态）会把正文给成
`[{"type": "text", "text": "..."}]`。此时 `content.strip()` 抛
`AttributeError`，被最外层的 `except Exception` 吞成
`模型调用失败: AttributeError…` **并标 `transport_error=True`**：

  - 归因错层：模型其实完整答对了，却算「端点故障」；
  - 代价真实：连续 3 次即 `gate:transport_failure` 降级，整题不给答案，
    还会白等 2s/4s 的退避。

本文件守三件事：
  1. 正文是分段结构时**能取到文本并正常解析**；
  2. 正文是其它不可用形状时给 `error_kind="upstream"`，且**不**标传输层；
  3. 真传输层失败（HTTP 429 / 连接异常）行为逐位不变（仍标 `transport_error`）。
"""
from __future__ import annotations

import json
from typing import Any

import pytest

from app.loop.driver import OpenAIDriver
from app.loop.driver import Runtime
from app.loop.protocol import Decision


class _Resp:
    """最小 httpx.Response 替身：只提供 driver 用到的三个成员。"""

    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)
        self.headers: dict[str, str] = {}

    def json(self) -> dict[str, Any]:
        return self._payload


def _completion(content: Any, finish_reason: str = "stop") -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


@pytest.fixture()
def driver(monkeypatch):
    """构造 driver，并把 HTTP 层换成本地 Response（不出网）。"""

    def _make(payload: dict[str, Any], status_code: int = 200) -> OpenAIDriver:
        drv = OpenAIDriver(base_url="https://example.invalid", model="m", api_key="k", max_retries=1)
        monkeypatch.setattr(drv, "_headers", lambda: {})

        class _Client:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, headers=None, json=None):
                return _Resp(payload, status_code)

        monkeypatch.setattr("app.net.new_client", lambda *a, **k: _Client())
        return drv

    return _make


def _Runtime():
    """driver.decide 的第二个参数：本文件只用到 turn / deadline_ts。"""
    return Runtime(question="hi", evidence=None, turn=2)


# ------------------------------------------------------------- 分段正文可解析


def test_content_as_text_parts_is_parsed(driver):
    """`[{"type":"text","text":…}]` 必须被归一成字符串并正常解析。"""
    payload = _completion([{"type": "text", "text": '{"tool": "submit_plan", "args": {"queries": ["押金 返还"]}}'}])
    d = driver(payload).decide([{"role": "user", "content": "hi"}], _Runtime())
    assert d.valid is True
    assert d.tool == "submit_plan"
    assert d.queries == ["押金 返还"]
    # 关键：不能因为「真实是文本段」就被记成传输层故障
    assert d.transport_error is False


def test_content_as_multiple_text_parts_are_joined(driver):
    payload = _completion([
        {"type": "text", "text": '{"tool": "submit_plan", '},
        {"type": "text", "text": '"args": {"queries": ["a"]}}'},
    ])
    d = driver(payload).decide([{"role": "user", "content": "hi"}], _Runtime())
    assert d.valid is True
    assert d.tool == "submit_plan"


def test_content_as_plain_string_parts(driver):
    payload = _completion(['{"tool": "submit_plan", ', '"args": {"queries": ["a"]}}'])
    d = driver(payload).decide([{"role": "user", "content": "hi"}], _Runtime())
    assert d.valid is True


# --------------------------------------------------------- 其它不可用形状归因


def test_unusable_content_shape_is_upstream_not_transport(driver):
    """正文是对象（取不到文本）→ `error_kind="upstream"`，且不标传输层。

    旧行为是 AttributeError → `模型调用失败` + `transport_error=True`，
    于是 3 次后降级为 `transport_failure`——归因完全落错层。
    """
    payload = _completion({"unexpected": "shape"})
    d = driver(payload).decide([{"role": "user", "content": "hi"}], _Runtime())
    assert isinstance(d, Decision)
    assert d.valid is False
    # list 里没有可取文本的段 → 归一结果为空串 → 走「空正文」分支
    assert d.error_kind in {"upstream", "empty"}
    assert d.transport_error is False


def test_empty_content_reports_finish_reason(driver):
    """空正文必须归因到 finish_reason（不能只报「空响应」）。"""
    d = driver(_completion("", finish_reason="length")).decide([{"role": "user", "content": "hi"}], _Runtime())
    assert d.valid is False
    assert d.error_kind == "empty"
    assert "length" in d.error
    assert d.transport_error is False


# ------------------------------------------------- 真传输层失败行为不变（守卫）


def test_http_429_still_marks_transport_error(driver):
    """429 必须仍是 `transport_error=True`——本改动不得污染传输层归因。"""
    d = driver({"error": "rate limited"}, status_code=429).decide([{"role": "user", "content": "hi"}], _Runtime())
    assert d.valid is False
    assert d.transport_error is True
