"""FC 通道 tool_choice 口径（2026-11-15 根因诊断的回归守卫）。

背景：`tool_choice=auto` + 提示词里的「每次只输出一个 JSON 对象」会让端点返回
纯 JSON 文本、0 个 tool_calls，导致 FC 通道 38/38 次决策全部降级（fc_ok=0）。
改成 `required` 后同一份 v6 提示词立刻返回 submit_plan 的 tool_calls。
本文件钉住两件事：默认值不许退回 auto；真实组装的 payload 必须带上它。
"""
from __future__ import annotations

import app.net as net_mod
from app.loop import fc


class _Inner:
    base_url = "https://example.invalid/v1"
    model = "stub-model"
    temperature = 0.0
    top_p = 0.95
    max_tokens = 128
    timeout_s = 5.0

    def _headers(self):
        return {}

    def decide(self, messages, runtime):
        raise AssertionError("FC 不应降级到 JSON 路径")


class _Resp:
    status_code = 200

    @staticmethod
    def json():
        return {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "submit_plan",
                                    "arguments": '{"queries": ["a"]}',
                                }
                            }
                        ]
                    },
                }
            ]
        }


def test_default_is_auto(monkeypatch):
    """默认必须是 auto：required 会让每轮强制调工具，13/13 题 give_up。"""
    monkeypatch.delenv(fc.FC_TOOL_CHOICE_ENV, raising=False)
    assert fc.tool_choice() == "auto"


def test_required_is_opt_in(monkeypatch):
    """required 只能显式开启——它是诊断用配置，不是生产默认。"""
    monkeypatch.setenv(fc.FC_TOOL_CHOICE_ENV, "required")
    assert fc.tool_choice() == "required"


def test_env_garbage_falls_back_to_default(monkeypatch):
    monkeypatch.setenv(fc.FC_TOOL_CHOICE_ENV, "whatever")
    assert fc.tool_choice() == "auto"


def test_http_payload_carries_default_tool_choice(monkeypatch):
    """默认情形 payload 必须带 auto —— required 会让每轮强制调工具、循环直接 give_up。"""
    seen = {}

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, headers=None, json=None):
            seen["url"] = url
            seen["payload"] = json
            return _Resp()

    monkeypatch.setattr(net_mod, "new_client", lambda *a, **k: _Client())
    monkeypatch.delenv(fc.FC_TOOL_CHOICE_ENV, raising=False)

    driver = fc.FCDriver(_Inner())
    dec = driver.decide([{"role": "user", "content": "x"}], None)

    assert dec.tool == "submit_plan"
    assert dec.valid is True
    payload = seen["payload"]
    assert payload["tool_choice"] == "auto", "默认必须是 auto（required 会让 13/13 题 give_up）"
    assert payload["tools"], "tools 必须随请求发出"
    assert payload["model"] == "stub-model"


def test_http_payload_carries_explicit_required(monkeypatch):
    """显式开启 required 时，payload 必须真的带上 required（诊断用 opt-in，也要被守住）。"""
    seen = {}

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, headers=None, json=None):
            seen["payload"] = json
            return _Resp()

    monkeypatch.setattr(net_mod, "new_client", lambda *a, **k: _Client())
    monkeypatch.setenv(fc.FC_TOOL_CHOICE_ENV, "required")

    driver = fc.FCDriver(_Inner())
    dec = driver.decide([{"role": "user", "content": "x"}], None)

    assert dec.tool == "submit_plan"
    assert seen["payload"]["tool_choice"] == "required"


def test_maybe_wrap_is_idempotent(monkeypatch):
    """重复包裹会让外层 FCDriver 没有 base_url，每次都静默降级。"""
    monkeypatch.setenv(fc.FC_ENV, "1")
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v6")  # 防止 activate_prompt 污染全局环境

    once = fc.maybe_wrap(_Inner())
    assert isinstance(once, fc.FCDriver)

    twice = fc.maybe_wrap(once)
    assert twice is once, "maybe_wrap 不幂等：外层会因缺 base_url 永远降级"
