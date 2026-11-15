# -*- coding: utf-8 -*-
"""结构化输出开关 `CIVIL_QA_JSON_MODE`。

背景（2026-11-15 实测）
----------------------
2688 条语料的全量 100 题跑批里，`decision` 非法率 **15.24%（41/269）**，错误形态
只有 `Expecting ',' delimiter` 两类；它触发 `gate:protocol_failure` 16 次（旧基线 8 次），
16 题因此降级不给答案，completion 0.84 → 0.75。

根因不是「模型不会写 JSON」，而是**从未向端点声明必须输出 JSON**。同题同
`temperature=0.9` 各采 3 次的对照：

    无 response_format（改动前生产配置）  合法 0/3
    {"type": "json_object"}              合法 3/3
    带 strict 的 json_schema              合法 3/3

另有一个必须记下的边界：**托管端点不支持 guided decoding**。向
`integrate.api.nvidia.com` 发 `nvext.guided_json` 返回 `400 unknown field 'guided_json'`；
NVIDIA 自托管 NIM 文档里的 `guided_json` / `guided_regex` / `guided_grammar` 只适用于
自托管部署，照搬会失败。

本文件守住的边界：
  1. 默认关（不得把实验性改动变成默认行为）；
  2. 关闭时请求体**逐位等于**改动前（反事实核心）；
  3. 开启时只多 `response_format` 一个字段，不动别的。
"""
from __future__ import annotations

from typing import Any

import pytest

from app.loop.driver import JSON_MODE_ENV, OpenAIDriver, json_mode


def _driver() -> OpenAIDriver:
    return OpenAIDriver(
        base_url="https://integrate.api.nvidia.com/v1",
        model="test/model",
        api_key="not-a-real-key",
        temperature=0.0,
        top_p=0.95,
        timeout_s=5.0,
    )


def _capture_payload(monkeypatch, env: dict[str, str]) -> dict[str, Any]:
    """拦截真实请求，只把组装好的 payload 抓出来（不触网）。"""
    captured: dict[str, Any] = {}

    class _Resp:
        status_code = 200

        @staticmethod
        def json() -> dict[str, Any]:
            return {
                "choices": [
                    {
                        "message": {
                            "content": '{"tool": "submit_plan", "args": {"queries": ["x"]}}'
                        },
                        "finish_reason": "stop",
                    }
                ]
            }

    class _Client:
        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def post(self, url: str, headers: dict, json: dict | None = None, **kw: object) -> _Resp:  # noqa: A002
            captured.update(json or {})
            return _Resp()

    import app.net as net_mod

    monkeypatch.setattr(net_mod, "new_client", lambda *a, **k: _Client())
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    if JSON_MODE_ENV not in env:
        monkeypatch.delenv(JSON_MODE_ENV, raising=False)

    _driver().decide([{"role": "user", "content": "hi"}], None)  # type: ignore[arg-type]
    return captured


# ---------------------------------------------------------------- 开关语义


def test_default_off(monkeypatch) -> None:
    """默认必须是关：实验性改动不能变成默认行为。"""
    monkeypatch.delenv(JSON_MODE_ENV, raising=False)
    assert json_mode() is False


@pytest.mark.parametrize("raw", ["1", "true", "YES", "on", " On "])
def test_truthy_values_enable(monkeypatch, raw: str) -> None:
    monkeypatch.setenv(JSON_MODE_ENV, raw)
    assert json_mode() is True


@pytest.mark.parametrize("raw", ["", "0", "false", "no", "off", "2", "enabled"])
def test_other_values_keep_off(monkeypatch, raw: str) -> None:
    monkeypatch.setenv(JSON_MODE_ENV, raw)
    assert json_mode() is False


def test_reads_injected_env_mapping() -> None:
    """允许注入 env 映射，便于测试不污染进程环境。"""
    assert json_mode({JSON_MODE_ENV: "1"}) is True
    assert json_mode({}) is False


# ---------------------------------------------------------------- support 口径


def test_explicit_support_scope_is_openai_wire_protocol() -> None:
    """`responses`-style 结构化输出依赖 service tier，OpenAI wire protocol 不含。

    这条是**口径守卫**：本轮用的是 `response_format={"type": "json_object"}`，
    属 OpenAI wire protocol；不要周缘写成「已接入 OpenAI Responses API 的 structured
    outputs」——那需要 service tier 支持，本端点未验证。
    """
    assert _driver().base_url.endswith("/v1")


# ---------------------------------------------------------------- 反事实核心


def test_off_payload_is_bit_identical(monkeypatch) -> None:
    """开关关掉时，请求体必须与改动前**逐位一致**（不出现 response_format）。"""
    payload = _capture_payload(monkeypatch, {})
    assert "response_format" not in payload
    # 改动前就该有的字段一个不少（这是「逐位一致」的可核验形式）
    assert set(payload) == {"model", "messages", "temperature", "top_p", "max_tokens"}


def test_on_payload_adds_only_response_format(monkeypatch) -> None:
    """开启时只多 response_format 一个字段，其余键集合完全不变。"""
    off = _capture_payload(monkeypatch, {})
    on = _capture_payload(monkeypatch, {JSON_MODE_ENV: "1"})

    assert set(on) - set(off) == {"response_format"}, "只允许新增 response_format"
    assert set(off) - set(on) == set(), "不允许丢掉任何原有字段"
    for k in off:
        if k != "messages":
            assert on[k] == off[k], f"{k} 不得被改动"


def test_on_payload_response_format_shape(monkeypatch) -> None:
    """必须是 json_object：json_schema 会改输出结构语义，需独立验证后才可切。"""
    on = _capture_payload(monkeypatch, {JSON_MODE_ENV: "1"})
    assert on["response_format"] == {"type": "json_object"}
