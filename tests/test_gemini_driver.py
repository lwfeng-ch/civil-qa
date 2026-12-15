# -*- coding: utf-8 -*-
"""Gemini 驱动：与 `OpenAIDriver` 同契约（`decide -> Decision`），离线注入 transport。

为什么不测真 API
----------------
CI/离线测试不能触网。本文件用 `transport` 注入假响应，验证三件事：
  1. 正常响应 → `Decision` 字段正确（tool/args 解析自 `steps[].model_output`）；
  2. 空正文 / 端点 error → `valid=False` 且 `error` 可归因（不是笼统「空响应」）；
  3. `response_format` 的 schema 从 `protocol.TOOLS` 派生，**不是第二份手写清单**。

第 3 条是本项目的核心纪律（白名单唯一来源），必须有守卫。
"""
from __future__ import annotations

from app.loop import gemini as G
from app.loop.protocol import TOOLS, Decision


def _resp(text: str, status: str = "completed") -> dict:
    return {
        "id": "v1_test",
        "status": status,
        "object": "interaction",
        "model": "gemini-4-hydrogen",
        "steps": [
            {"type": "thought", "signature": "xxx"},
            {"type": "model_output", "content": [{"type": "text", "text": text}]},
        ],
    }


def _driver(monkeypatch, responses: list) -> tuple[G.GeminiDriver, list[dict]]:
    seen: list[dict] = []

    def transport(payload: dict) -> object:
        seen.append(payload)
        return responses.pop(0) if responses else _resp("{}")

    return (
        G.GeminiDriver(
            base_url="https://generativelanguage.googleapis.com/v1beta",
            model="gemini-4-hydrogen",
            api_key="not-real",
            transport=transport,
        ),
        seen,
    )


# ---------------------------------------------------------------- 正常路径


def test_valid_decision(monkeypatch) -> None:
    drv, _ = _driver(monkeypatch, [_resp('{"tool": "submit_plan", "args": {"queries": ["a"]}}')])
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert isinstance(dec, Decision)
    assert dec.valid is True
    assert dec.tool == "submit_plan"
    assert dec.args == {"queries": ["a"]}


def test_output_text_extracted_from_steps_not_thought(monkeypatch) -> None:
    """正文只取 model_output 步，绝不把 thought 的 signature 当正文。"""
    data = {
        "steps": [
            {"type": "thought", "signature": "SHOULD-NOT-APPEAR"},
            {"type": "model_output", "content": [{"type": "text", "text": '{"tool":"submit_answer","args":{}}'}]},
        ]
    }
    assert "SHOULD-NOT-APPEAR" not in G.extract_output_text(data)


def test_output_text_falls_back_to_direct_field() -> None:
    assert G.extract_output_text({"output_text": "abc"}) == "abc"


def test_multi_part_content_concatenated() -> None:
    data = {"steps": [{"type": "model_output", "content": [{"type": "text", "text": '{"a"'}, {"type": "text", "text": ':1}'}]}]}
    assert G.extract_output_text(data) == '{"a":1}'


# ---------------------------------------------------------------- 失败路径


def test_empty_output_is_invalid_with_reason(monkeypatch) -> None:
    drv, _ = _driver(monkeypatch, [{"status": "completed", "steps": []}])
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert dec.valid is False
    assert dec.error, "空正文必须给出可归因原因"
    assert "无正文" in dec.error or "steps" in dec.error


def test_endpoint_error_is_invalid(monkeypatch) -> None:
    drv, _ = _driver(monkeypatch, [{"error": {"code": 429, "message": "rate limited"}}])
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert dec.valid is False
    assert "429" in dec.error or "rate limited" in dec.error


def test_transport_exception_degrades_not_raises(monkeypatch) -> None:
    """传输层异常不得让主链路崩——返回 valid=False，由引擎纠偏。"""
    def boom(payload):
        raise RuntimeError("network down")

    drv = G.GeminiDriver(base_url="https://x/v1beta", model="m", api_key="k", transport=boom)
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert dec.valid is False
    assert "network down" in dec.error
    assert drv.last_fallback_reason


def test_invalid_json_from_model_is_invalid(monkeypatch) -> None:
    drv, _ = _driver(monkeypatch, [_resp("这不是 JSON")])
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert dec.valid is False


def test_unknown_tool_rejected(monkeypatch) -> None:
    drv, _ = _driver(monkeypatch, [_resp('{"tool": "delete_database", "args": {}}')])
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert dec.valid is False
    assert "未知工具" in dec.error


# ---------------------------------------------------------------- 请求体


def test_payload_has_required_fields(monkeypatch) -> None:
    drv, seen = _driver(monkeypatch, [_resp('{"tool":"submit_plan","args":{"queries":["a"]}}')])
    drv.decide([{"role": "system", "content": "SYS"}, {"role": "user", "content": "U"}])
    p = seen[0]
    assert p["model"] == "gemini-4-hydrogen"
    assert "input" in p and "generation_config" in p
    assert p["system_instruction"] == "SYS", "system 必须是独立字段，不混进 input"


def test_schema_derived_from_tools(monkeypatch) -> None:
    """schema 的工具名必须来自 protocol.TOOLS——不得有第二份手写清单。"""
    schema = G.decision_schema()
    assert set(schema["properties"]["tool"]["enum"]) == set(TOOLS)
    assert schema["required"] == ["tool", "args"]


def test_schema_follows_tools_changes() -> None:
    """强断言：给一份不同的 TOOLS，schema 必须跟着变（证明是派生的，不是快照）。"""
    fake = {"only_one": {"args": {}, "desc": "d"}}
    schema = G.decision_schema(fake)
    assert schema["properties"]["tool"]["enum"] == ["only_one"]


# ---------------------------------------------------------------- args 必填守卫


def test_args_require_tool_specific_fields() -> None:
    """每个工具都必须声明自己的必填参数，不许交空 args。

    回归背景（2026-12-13 真实 API 实测）：旧 schema 把 args 写成宽松的
    `{"type": "object"}`、无任何 required，托管端点遵守其最低要求，
    于是 `gemini-4-hydrogen` 稳定返回 `{"tool":"submit_plan","args":{}}`。
    工具名对、JSON 合法、parse_decision 判 valid，但 queries 为空 ——
    引擎判空计划走 `_idle()`，连续 3 轮后 `gate=idle_loop` 降级：
    24.7s 给出「系统未能完成」，而同一题关掉 schema 后 79.7s passed。

    反事实：把 decision_schema 里的 args 改回 `{"type": "object"}`，本用例变红。
    """
    schema = G.decision_schema()
    variants = schema["properties"]["args"]["anyOf"]
    required_by_variant = {tuple(sorted(v["required"])) for v in variants}
    assert ("queries",) in required_by_variant, "submit_plan 必须要求 queries"
    assert ("query",) in required_by_variant, "search_knowledge 必须要求 query"
    assert ("answer",) in required_by_variant, "submit_answer 必须要求 answer"


def test_optional_dimensions_not_required() -> None:
    """submit_answer 的 dimensions 是可选字段（TOOLS 里明写「可选」），不得进 required。"""
    schema = G.decision_schema()
    for v in schema["properties"]["args"]["anyOf"]:
        assert "dimensions" not in (v.get("required") or []), v


def test_top_level_required_unchanged() -> None:
    """顶层 required 仍是 ["tool", "args"]——既有契约不变（增强只在 args 内部）。"""
    assert G.decision_schema()["required"] == ["tool", "args"]


def test_schema_with_no_known_args_falls_back_to_loose_object() -> None:
    """派生源里没有任何可识别参数时，args 退回宽松 object，不产出非法 schema。"""
    schema = G.decision_schema({"weird": {"args": {"whatever": "x"}, "desc": "d"}})
    assert schema["properties"]["args"] == {"type": "object"}


def test_payload_carries_response_format_by_default(monkeypatch) -> None:
    drv, seen = _driver(monkeypatch, [_resp('{"tool":"submit_plan","args":{"queries":["a"]}}')])
    drv.decide([{"role": "user", "content": "hi"}])
    rf = seen[0].get("response_format")
    assert rf is not None
    assert rf["mime_type"] == "application/json"
    assert "schema" in rf


def test_schema_can_be_disabled(monkeypatch) -> None:
    monkeypatch.setenv(G.SCHEMA_ENV, "0")
    drv, seen = _driver(monkeypatch, [_resp('{"tool":"submit_plan","args":{"queries":["a"]}}')])
    drv.decide([{"role": "user", "content": "hi"}])
    assert "response_format" not in seen[0]


def test_headers_carry_api_key_and_revision() -> None:
    drv = G.GeminiDriver(base_url="https://x/v1beta", model="m", api_key="K123")
    h = drv._headers()
    assert h["x-goog-api-key"] == "K123"
    assert h["Api-Revision"] == G.API_REVISION


def test_no_key_leak_in_decision_error(monkeypatch) -> None:
    """错误信息里不得出现 api key。"""
    def boom(payload):
        raise RuntimeError("connection reset")

    drv = G.GeminiDriver(base_url="https://x/v1beta", model="m", api_key="SECRET-KEY-XYZ", transport=boom)
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert "SECRET-KEY-XYZ" not in (dec.error or "")


# ---------------------------------------------------------------- 传输层归因


def test_429_is_marked_as_transport_error() -> None:
    """429 必须标 transport_error=True，否则会被引擎记成 protocol_failure。

    回归背景（2026-12-13 真实 API 实测）：Gemini 免费层 5 requests/min，
    一题 Agent Loop 要 3–5 次调用，必然撞 429。旧 GeminiDriver 从不设置
    transport_error，引擎于是按「模型连续 2 次写非法 JSON」处理，
    写出 `gate=protocol_failure` 并把整题判死 —— 归因落在错误的一层，
    真因（限流）在 checks 里完全看不见。

    反事实：删掉 decide 里那段 is_transport 计算，本用例变红。
    """
    def limited(payload):
        raise G.GeminiError(
            'HTTP 429: {"error":{"message":"Rate limit exceeded (limit: 5 requests per minute)"}}',
            status_code=429,
        )

    drv = G.GeminiDriver(base_url="https://x/v1beta", model="m", api_key="k", transport=limited)
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert dec.valid is False
    assert dec.transport_error is True, "429 必须被识别为传输层失败"
    assert "429" in dec.error and "Rate limit" in dec.error


def test_4xx_non_retryable_is_not_transport_error() -> None:
    """400/401/403 是请求本身的问题，不得算传输层——否则会骗引擎「等一等就好」。"""
    for code in (400, 401, 403, 404):
        def bad(payload, _code=code):
            raise G.GeminiError(f"HTTP {_code}: bad request", status_code=_code)

        drv = G.GeminiDriver(base_url="https://x/v1beta", model="m", api_key="k", transport=bad)
        dec = drv.decide([{"role": "user", "content": "hi"}])
        assert dec.valid is False
        assert dec.transport_error is False, f"HTTP {code} 不应被当成传输层失败"


def test_timeout_is_transport_error() -> None:
    """超时/连接重置同属传输层（模型根本没被问到，纠偏无效）。"""
    def slow(payload):
        raise TimeoutError("read timed out")

    drv = G.GeminiDriver(base_url="https://x/v1beta", model="m", api_key="k", transport=slow)
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert dec.valid is False
    assert dec.transport_error is True


def test_gemini_error_carries_status_code() -> None:
    """GeminiError 必须能携带状态码，否则 decide 无法分层归因。"""
    e = G.GeminiError("x", status_code=429)
    assert e.status_code == 429
    assert G.GeminiError("y").status_code is None


# ---------------------------------------------------------------- incomplete 语义


def test_incomplete_is_diagnosed_not_silent_empty() -> None:
    """`status=incomplete` 必须被显式诊断。

    2026-11-15 实测：Gemini 4 先产生 thought token，`max_output_tokens=32` 时思考
    吃掉 29 个，响应变成 `status=incomplete` + `steps=[]`。若只报「空响应」，
    页面会把一次失败显示成「连接成功」——这是典型的静默误报。
    """
    data = {
        "status": "incomplete",
        "steps": [],
        "usage": {"total_thought_tokens": 29, "total_output_tokens": 3},
    }
    msg = G.describe_empty(data)
    assert "incomplete" in msg
    assert "29" in msg  # 把 thought token 数报出来，便于定位预算不足


def test_incomplete_decision_is_invalid(monkeypatch) -> None:
    drv, _ = _driver(monkeypatch, [{"status": "incomplete", "steps": [], "usage": {}}])
    dec = drv.decide([{"role": "user", "content": "hi"}])
    assert dec.valid is False
    assert "incomplete" in (dec.error or "")
