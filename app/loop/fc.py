"""Function Calling（原生工具调用）通道。

为什么单独一层
--------------
JSON 协议的问题是「模型自由生成 JSON」：2026-11-14 的跑批里 307 次决策有 32 次
（10.4%）输出非法 JSON，全部烧在解码上。Function calling 把「工具名 + 参数」交给
端点做结构化约束，理论上能从源头消除这一类失败。

但「理论上」不等于「已实测」：本轮**没有**调真实 API、**没有**跑真实跑批。本模块
只保证离线可验证的三件事：

  1. tools 的 JSON Schema 由 `protocol.TOOLS` 同源生成，不存在第二份手写清单；
  2. `CIVIL_QA_FC=1` 时 FC 为主通道；
  3. FC 任何一步失败都降级回 JSON 路径，且降级结果与纯 JSON 路径**逐位一致**。

降级为什么能逐位一致
--------------------
`FCDriver.decide` 只在 FC 通道成功时提前返回；失败时**只调用一次** `inner.decide`，
而 FC 尝试不触碰 inner 的任何状态（turn / 剧本计数）。所以同一初始状态下的两个
driver，最终返回的 `Decision` 全字段相等。
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable

from .. import consultation
from .protocol import TOOLS, Decision, tools_schema

FC_ENV = "CIVIL_QA_FC"
FC_PROMPT_VERSION = "v9"
RAW_HEAD_LIMIT = 300

#: 注入式传输：`(messages, tools) -> chat.completions 响应 dict`。
#: 测试用它注入离线假响应；生产用 `FCDriver._http_send`。
Transport = Callable[[list[dict], list[dict]], Any]


def fc_enabled() -> bool:
    return os.getenv(FC_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


FC_TOOL_CHOICE_ENV = "CIVIL_QA_FC_TOOL_CHOICE"
FC_TOOL_CHOICE_DEFAULT = "auto"
_ALLOWED_TOOL_CHOICE = frozenset({"auto", "required", "any", "none"})


def tool_choice() -> str:
    """FC 请求的 tool_choice。**默认 auto**，`required` 是显式 opt-in。

    2026-11-15 两次真实跑批定死了两个方向都不通（reports/FC诊断-2026-11-15.md）：

    - `auto`：v5/v6 正文都含「每次只输出一个 JSON 对象」，模型服从文本约束、把决策
      写成 JSON 字符串，38/38 次决策无一返回 tool_calls（`fc_ok=0`），非法率 10.53%。
    - `required`：非法率确实归零（75 次决策 0 非法），但**把循环打死**——13/13 题
      `give_up`、完成率 0.0000、引用 13 题全为 0，token 从 127,850 涨到 239,287
      （单题均值 9,834 → 18,406），并超出该线 14 万闸门近 10 万。

    所以默认只能是 `auto`：`required` 会让「每轮都必须调工具」，模型失去交出答案的
    出口，引擎在零引用补救上反复重试直到放弃。真正可行的路是另做一个去掉 JSON-only
    约束的提示词版本（实验已证 53 字符最小提示词 + auto 能拿到 tool_calls），属新功能。
    守卫见 `tests/test_fc_tool_choice.py`（默认须为 auto，`required` 只能显式开启）。
    """
    raw = os.getenv(FC_TOOL_CHOICE_ENV, "").strip().lower()
    if raw in _ALLOWED_TOOL_CHOICE:
        return raw
    return FC_TOOL_CHOICE_DEFAULT


def raw_head(text: str | None, limit: int = RAW_HEAD_LIMIT) -> str:
    """非法 / 不可解析输出的留痕片段：前 300 字符，绝不再长。"""
    return (text or "")[:limit]


class FCFallback(Exception):
    """FC 通道不可用：调用方应降级到 JSON 路径。"""


def activate_prompt() -> str:
    """FC 模式默认用 v9 提示词；用户显式设置的版本优先，不覆盖。

    为什么 v8 → v9（2026-11-15 分段消融，四变体 8,642 token）：v8 已删掉那句 JSON-only
    自然语言约束，实测**仍然 0 个 tool_calls**；真正的压制源是「## 输出格式」后面那行
    JSON 示例 `{"tool": "工具名", "args": {...}}` —— 模型看到它就照着写 JSON 文本。
    其余 4.5k 字符原样保留、只删这一节，tool_calls 立刻出现（n_tool_calls=1）。
    反证：把工具清单压成紧凑一行**无效**（仍 0），所以不是「提示词太长」。
    详见 reports/FC诊断-2026-11-15.md §8。

    为什么从 v6 换成 v8：v6 只是「在 v5 上加了通道说明」，正文仍写着「每次只输出一个
    JSON 对象」，实测 38/38 次决策因此没有 tool_calls（fc_ok=0）；v8 把那一条替换成
    「优先用工具调用提交决策 + 保留 JSON 回退格式」，见 reports/FC诊断-2026-11-15.md。
    沿用「用户显式设置优先」的语义：诊断复现要能钉住 v5/v6，不能被这里覆盖。
    """
    if not os.getenv("CIVIL_QA_PROMPT", "").strip():
        os.environ["CIVIL_QA_PROMPT"] = FC_PROMPT_VERSION
    return os.getenv("CIVIL_QA_PROMPT", "").strip().lower()


def _coerce_args(raw_args: Any) -> dict[str, Any]:
    """工具参数归一为 dict；非法即抛 FCFallback（交给 JSON 路径）。"""
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError as e:
            raise FCFallback(f"工具参数不是合法 JSON: {e}") from e
        if isinstance(parsed, dict):
            return parsed
        raise FCFallback("工具参数不是对象")
    raise FCFallback("工具参数缺失或为空")


def decision_from_response(data: Any) -> Decision:
    """把一次 chat.completions 响应解析成 `Decision`；不可用时抛 `FCFallback`。

    以下情况都视为「FC 通道不可用」，一律抛 FCFallback 让调用方降级：
    响应不是对象 / 端点 error / 没有 choices / 没有 tool_calls /
    工具名不在白名单 / 参数不可解析。
    """
    if not isinstance(data, dict):
        raise FCFallback("FC 响应不是 JSON 对象")
    if data.get("error"):
        raise FCFallback(f"端点报错: {str(data['error'])[:200]}")
    choices = data.get("choices") or []
    if not choices:
        raise FCFallback("FC 响应缺少 choices")
    message = choices[0].get("message") or {}
    calls = message.get("tool_calls") or []
    if not calls:
        raise FCFallback("响应没有 tool_calls（端点可能不支持 function calling）")
    call = calls[0] or {}
    fn = call.get("function") or {}
    name = str(fn.get("name") or "").strip()
    raw_args = fn.get("arguments")
    raw = raw_args if isinstance(raw_args, str) else json.dumps(raw_args, ensure_ascii=False)
    if name not in TOOLS:
        raise FCFallback(f"未知工具: {name!r} raw_head={raw_head(raw)!r}")
    args = _coerce_args(raw_args)
    # 容忍多余参数：Schema 之外的字段不参与执行，丢弃但不报错
    known = set(TOOLS[name]["args"])
    args = {k: v for k, v in args.items() if k in known}
    # native_call=True 让引擎把这一轮回填成原生 tool_calls 形态而非 JSON 文本，
    # 否则历史里会重新出现 JSON 示例、把后续轮次推回「写 JSON 而不是调工具」。
    return Decision(name, args, str(raw), native_call=True)


class FCDriver:
    """FC 为主、JSON 为兜底的包装驱动。

    `inner` 是普通 `Driver`（`OpenAIDriver` 或 `FakeDriver`），只在 FC 失败时被调用。
    """

    def __init__(self, inner: Any, transport: Transport | None = None) -> None:
        self.inner = inner
        self.transport = transport
        self.last_fallback_reason = ""

    def decide(self, messages: list[dict], runtime: Any) -> Decision:
        self.last_fallback_reason = ""
        import time

        deadline_ts = consultation.earlier_deadline(float(getattr(runtime, "deadline_ts", 0.0) or 0.0))
        if deadline_ts and time.time() >= deadline_ts:
            return Decision(
                "", {}, "", valid=False,
                error="deadline_exceeded: 总耗时超过 wall_time 上限",
                transport_error=True,
            )
        try:
            return decision_from_response(self._send(messages, deadline_ts=deadline_ts))
        except FCFallback as e:
            self.last_fallback_reason = str(e)
        except Exception as e:  # noqa: BLE001 - 传输层任何异常都只能降级，不能让主流程崩
            self.last_fallback_reason = f"{type(e).__name__}: {e}"
        if consultation.enabled("deadline") and deadline_ts and time.time() >= deadline_ts:
            return Decision("", valid=False, error="deadline_exceeded: 总耗时超过 wall_time 上限", transport_error=True)
        return self.inner.decide(messages, runtime)

    def _send(self, messages: list[dict], deadline_ts: float = 0.0) -> Any:
        if self.transport is not None:
            return self.transport(messages, tools_schema())
        return self._http_send(messages, deadline_ts=deadline_ts)

    def _http_send(self, messages: list[dict], deadline_ts: float = 0.0) -> Any:
        """真实 FC 请求。本轮范围不触网，测试一律注入 transport。"""
        from ..net import new_client
        import time

        inner = self.inner
        base_url = getattr(inner, "base_url", "")
        if not base_url:
            raise FCFallback("底层 driver 无 base_url，无法发起 FC 请求")
        payload = {
            "model": getattr(inner, "model", ""),
            "messages": messages,
            "tools": tools_schema(),
            "tool_choice": tool_choice(),
            "temperature": getattr(inner, "temperature", 0.0),
            "top_p": getattr(inner, "top_p", 0.95),
            "max_tokens": getattr(inner, "max_tokens", 16384),
        }
        url = f"{base_url.rstrip('/')}/chat/completions"
        headers = inner._headers() if hasattr(inner, "_headers") else {}
        timeout_s = float(getattr(inner, "timeout_s", 120.0))
        if deadline_ts:
            remaining = deadline_ts - time.time()
            if remaining <= 0:
                raise FCFallback("deadline_exceeded: 总耗时超过 wall_time 上限")
            timeout_s = min(timeout_s, remaining) if consultation.enabled("deadline") else max(0.5, min(timeout_s, remaining))
        with new_client(timeout_s) as client:
            r = client.post(
                url, headers=headers, json=payload, **consultation.post_timeout(timeout_s, deadline_ts)
            )
        if r.status_code >= 400:
            raise FCFallback(f"HTTP {r.status_code}: {(r.text or '')[:200]}")
        return r.json()


def maybe_wrap(driver: Any) -> Any:
    """按 `CIVIL_QA_FC` 决定是否套一层 FC；未启用时原样返回同一个对象。

    **必须幂等**：`build_driver()` 在 FC 启用时已经套过一层，若调用方再包一次，
    外层 `FCDriver` 的 `inner` 是没有 `base_url` / `_headers` 的 `FCDriver`，
    于是每次 `_http_send` 都抛 `FCFallback("底层 driver 无 base_url")` 并静默降级——
    表现是「FC 从不生效」，但日志里只有一句 fallback reason，极易被误读成端点问题。
    2026-11-15 实测踩到过：探针里写了 `maybe_wrap(build_driver(cfg))`，
    外层降级、真正跑通的是内层。守卫见 `tests/test_fc_tool_choice.py::test_maybe_wrap_is_idempotent`。
    """
    if not fc_enabled():
        return driver
    if isinstance(driver, FCDriver):
        return driver
    activate_prompt()
    return FCDriver(driver)
