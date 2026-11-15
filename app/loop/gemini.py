"""Gemini 驱动：把 Google Interactions API 适配成与 `OpenAIDriver` 相同的 `decide` 契约。

为什么单独一个 driver 而不是给 OpenAIDriver 加一堆 if
----------------------------------------------------
两者协议差异是**结构性**的，不是字段级：

    OpenAIDriver            GeminiDriver
    ─────────────────────── ──────────────────────────────────────────
    POST /chat/completions   POST /interactions（Api-Revision 头）
    choices[0].message       steps[] 里 type==model_output 的 content[]
    .content 是 JSON 字符串   .output_text 是拼接后的文本
    response_format          response_format 的 schema 形状不同

塞进一个类会让 `decide` 变成双协议分支，且 `_http_send` 的观测标签、重试语义都要分叉。
分开之后，`build_driver` 按 `api_style` 选实现，`Decision` / `parse_decision` 完全复用——
**协议差异只在这一层，上层引擎无感**。

结构化输出
----------
Gemini 的 `response_format` 支持 JSON Schema 精确约束（实测产出的
`{"tool": "...", "args": {...}}` 与 schema 完全一致）。这比 NVIDIA 托管端点更强：
后者只支持 `{"type": "json_object"}`，`nvext.guided_json` 会 400。

本 driver 默认**开启** schema 约束（`CIVIL_QA_GEMINI_SCHEMA` 可关）。为什么不跟随
全局 `CIVIL_QA_JSON_MODE`：那个开关是给 OpenAI 兼容端点用的，语义是「只要求合法 JSON」；
Gemini 这边的能力更强（约束到 schema），若降级成 json_object 反而丢掉优势。
但为保持「新增行为默认关」的纪律，**整个 GeminiDriver 只在用户显式选择 gemini
provider 时才被构造**，不选则 `build_driver` 行为逐位不变。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable

from .protocol import Decision, TOOLS, parse_decision

#: 结构化输出开关（Gemini 专用）。默认开——因为本 driver 只在显式选 gemini 时构造，
#: 「新增行为默认关」由 provider 选择本身保证。
SCHEMA_ENV = "CIVIL_QA_GEMINI_SCHEMA"
#: API 版本头。Google 要求显式声明，缺失会 400。
API_REVISION = "2026-05-20"

_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off"}

#: 注入式传输：`(payload) -> interaction dict`。测试用它注入离线假响应。
Transport = Callable[[dict[str, Any]], Any]


def schema_enabled(env: dict[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    raw = str(src.get(SCHEMA_ENV, "")).strip().lower()
    if raw in _FALSY:
        return False
    if raw in _TRUTHY:
        return True
    return True  # 默认开，理由见模块注释


def decision_schema(tools: dict[str, dict] | None = None) -> dict[str, Any]:
    """从 `TOOLS`（白名单唯一来源）派生 JSON Schema，供 `response_format` 使用。

    绝不在本文件手写第二份工具清单——那会让白名单分叉。
    """
    src = TOOLS if tools is None else tools
    names = list(src)
    # args 用宽松的 object：不同工具的 args 结构不同，用一个统一 schema 会压迫模型
    # 在不合适的工具上填不属于它的字段。工具名用 enum 约束住即可——那是真正需要
    # 防错的地方（写错工具名 = 决策无效）。
    return {
        "type": "object",
        "properties": {
            "tool": {"type": "string", "enum": names},
            "args": {"type": "object"},
        },
        "required": ["tool", "args"],
    }


class GeminiError(RuntimeError):
    """Gemini 调用失败。调用方据此降级，而不是让主链路崩。"""


class GeminiDriver:
    """Google Interactions API 的 `Driver` 实现。

    与 `OpenAIDriver` 的契约完全一致：`decide(messages, runtime) -> Decision`。
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        temperature: float = 0.0,
        top_p: float = 0.95,
        timeout_s: float = 120.0,
        max_output_tokens: int = 8192,
        context_window: int = 1_000_000,
        transport: Transport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.provider = "google"
        self.temperature = temperature
        self.top_p = top_p
        self.timeout_s = timeout_s
        self.max_output_tokens = max_output_tokens
        self.context_window = context_window
        self.transport = transport
        self.last_fallback_reason = ""

    # ---------------------------------------------------------------- 内部

    def _headers(self) -> dict[str, str]:
        return {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
            "Api-Revision": API_REVISION,
        }

    def _flatten(self, messages: list[dict]) -> tuple[str, str]:
        """把 OpenAI 风格的 messages 折成 (system_text, user_text)。

        Interactions API 的 `input` 是字符串或 step 列表；本系统每轮只传
        system + 若干历史 + 本轮 user，折成一个带标注的字符串最稳，
        也避免构造 step 时漏掉 assistant 的 tool 序列。
        """
        sys_parts: list[str] = []
        convo: list[str] = []
        for m in messages:
            role = str(m.get("role") or "user")
            content = m.get("content")
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            if not text:
                continue
            if role == "system":
                sys_parts.append(text)
            elif role == "assistant":
                convo.append(f"[助手] {text}")
            elif role == "user":
                convo.append(f"[用户] {text}")
            else:
                # tool / 其他角色：保留原文但标注，避免丢失观察结果
                convo.append(f"[{role}] {text}")
        system = "\n\n".join(sys_parts)
        return system, "\n\n".join(convo)

    def _payload(self, messages: list[dict]) -> dict[str, Any]:
        system, user = self._flatten(messages)
        payload: dict[str, Any] = {
            "model": self.model,
            "input": user,
            "generation_config": {
                "temperature": self.temperature,
                "top_p": self.top_p,
                "max_output_tokens": self.max_output_tokens,
            },
        }
        # system_instruction 是独立字段，不混进 input——混进去会让模型把系统约束
        # 当成用户话术的一部分，约束力变弱。
        if system:
            payload["system_instruction"] = system
        if schema_enabled():
            payload["response_format"] = {
                "type": "text",
                "mime_type": "application/json",
                "schema": decision_schema(),
            }
        return payload

    def _send(self, payload: dict[str, Any]) -> Any:
        if self.transport is not None:
            return self.transport(payload)
        return self._http_send(payload)

    def _http_send(self, payload: dict[str, Any]) -> Any:
        from ..net import new_client

        url = f"{self.base_url}/interactions"
        last: Exception | None = None
        for attempt in range(3):
            try:
                with new_client(self.timeout_s) as client:
                    r = client.post(url, headers=self._headers(), json=payload)
                if r.status_code >= 400:
                    body = (r.text or "")[:300]
                    # 429 是限流，值得退避重试；4xx 其它（400/401/403/404）重试无意义
                    if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                        time.sleep(min(2 ** attempt, 8))
                        last = GeminiError(f"HTTP {r.status_code}: {body}")
                        continue
                    raise GeminiError(f"HTTP {r.status_code}: {body}")
                return r.json()
            except GeminiError:
                raise
            except Exception as e:  # noqa: BLE001  传输层异常交给上层降级
                last = e
                if attempt < 2:
                    time.sleep(min(2 ** attempt, 8))
                    continue
                raise
        raise GeminiError(f"请求失败：{last}")

    # ---------------------------------------------------------------- 契约

    def decide(self, messages: list[dict], runtime: Any = None) -> Decision:
        """与 `OpenAIDriver.decide` 同契约：返回 `Decision`，非法不抛异常。"""
        self.last_fallback_reason = ""
        try:
            data = self._send(self._payload(messages))
        except Exception as e:  # noqa: BLE001  任何传输失败都转化为「非法决策」
            self.last_fallback_reason = f"{type(e).__name__}: {e}"
            return Decision("", {}, "", valid=False, error=self.last_fallback_reason)

        text = extract_output_text(data)
        if not text.strip():
            reason = describe_empty(data)
            self.last_fallback_reason = reason
            return Decision("", {}, "", valid=False, error=reason)
        # 复用既有解析链：五步容错（围栏 / 截断 / 转义 / 补括号）全部共享，
        # 不在这里另写一份 JSON 解析。
        return parse_decision(text)


def extract_output_text(data: Any) -> str:
    """从 interaction 响应里取正文。

    Interactions API 的正文在 `steps[]` 中 `type == "model_output"` 的
    `content[]` 里；thought 步不进正文（那是思维链，不是决策）。
    """
    if not isinstance(data, dict):
        return ""
    # SDK 风格字段优先（defensive：托管端点有时直接给 output_text）
    direct = data.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct
    parts: list[str] = []
    for step in data.get("steps") or []:
        if not isinstance(step, dict):
            continue
        if step.get("type") != "model_output":
            continue
        for c in step.get("content") or []:
            if isinstance(c, dict) and c.get("type") == "text":
                t = c.get("text")
                if isinstance(t, str):
                    parts.append(t)
    return "".join(parts)


def describe_empty(data: Any) -> str:
    """空正文时给出可归因的原因，不要只报「空响应」。

    特别注意 `status=incomplete`：Gemini 4 会先产生 thought token，若输出预算太小
    （实测 `max_output_tokens=32` 时思考吃掉 29 个），响应会是
    `status=incomplete` + `steps=[]`，看起来像「连接成功但空回复」。
    2026-11-15 实测踩到过，必须显式指出来，否则页面会把失败显示成成功。
    """
    if not isinstance(data, dict):
        return "响应不是 JSON 对象"
    if data.get("error"):
        return f"端点报错: {str(data['error'])[:200]}"
    status = data.get("status")
    steps = data.get("steps") or []
    kinds = [str(s.get("type")) for s in steps if isinstance(s, dict)]
    if status == "incomplete":
        usage = data.get("usage") or {}
        return (
            "响应不完整（status=incomplete）：可能输出预算被思考 token 吃掉或触发安全拦截。"
            f"thought_tokens={usage.get('total_thought_tokens')}, "
            f"output_tokens={usage.get('total_output_tokens')}"
        )
    return f"响应无正文（status={status!r}, steps={kinds[:6]}）"
