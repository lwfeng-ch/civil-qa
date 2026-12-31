"""驱动层：把一次决策抽象为「输入消息 -> 一个工具调用」。

两种实现：
  - OpenAIDriver：OpenAI 兼容接口（DeepSeek / 通义 / vLLM 等），JSON 协议
  - FakeDriver：脚本化假模型，用于端到端测试与离线演示，不产生任何 API 成本

Function Calling 版本作为后续增强位（结构相同，仅替换 decide 的解析部分）。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Protocol

from .. import consultation
from ..chat.jobs import Cancelled, checkpoint, wait_retry
from ..observe.recorder import external_call
from .evidence import EvidencePool
from .protocol import Decision, parse_decision

#: 结构化输出开关（默认关）。取值语义与其他开关一致：1/true/yes/on 为开。
JSON_MODE_ENV = "CIVIL_QA_JSON_MODE"
_TRUTHY = {"1", "true", "yes", "on"}


def json_mode(env: dict[str, str] | None = None) -> bool:
    """是否在请求体加 `response_format={"type": "json_object"}`。

    **默认关**，开启后请求体才会多这个字段；关闭时与改动前逐位一致。

    实测依据（2026-11-15）：全量 100 题跑批非法率 15.24%（41/269 decision），
    错误形态全是 `Expecting ',' delimiter`；同题同 temperature=0.9 各采 3 次对照，
    无 `response_format` 时合法 0/3，加 `{"type":"json_object"}` 后 3/3 合法。
    详见 `reports/预注册-JSON模式-2026-11-15.md`。

    注意托管端点**不支持** guided decoding：向 `integrate.api.nvidia.com` 发
    `nvext.guided_json` 会 `400 unknown field 'guided_json'`。NVIDIA 自托管 NIM 文档里
    那套 `guided_json` / `guided_regex` / `guided_grammar` 只适用于自托管部署。
    """
    src = os.environ if env is None else env
    return str(src.get(JSON_MODE_ENV, "")).strip().lower() in _TRUTHY


@dataclass
class Runtime:
    """驱动层可读的运行态视图（只读，避免模型侧影响控制流）。"""

    question: str
    evidence: EvidencePool
    turn: int = 0
    #: 墙钟死线的 epoch 秒（0 = 无死线）。引擎每轮传入；
    #: driver 用它收紧单次 HTTP 超时并在退避前检查是否已超时。
    deadline_ts: float = 0.0


class Driver(Protocol):
    def decide(self, messages: list[dict], runtime: Runtime) -> Decision: ...


def estimate_tokens(messages: list[dict], reply: str = "") -> int:
    text = json.dumps(messages, ensure_ascii=False) + reply
    return max(1, int(len(text) / 2.2))


class OpenAIDriver:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        temperature: float = 0.0,
        top_p: float = 0.95,
        timeout_s: float = 120.0,
        reasoning: bool = False,
        disable_thinking: bool = False,
        referer: str = "",
        app_name: str = "",
        max_retries: int = 3,
        max_tokens: int = 16384,
        max_tokens_cap: int = 65536,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        # 只用于观测标签，不影响请求；从端点判断，避免「配了 openai 却连的是别家」的错觉
        self.provider = "nvidia" if "nvidia" in self.base_url else "openai-compatible"
        self.temperature = temperature
        self.top_p = top_p
        self.timeout_s = timeout_s
        self.reasoning = reasoning
        self.disable_thinking = disable_thinking
        self.referer = referer
        self.app_name = app_name
        self.max_retries = max_retries
        self.max_tokens = max_tokens
        self.max_tokens_cap = max_tokens_cap

    def _headers(self) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        # OpenRouter 用这两个头做应用归因，缺失不影响调用，但便于在后台区分来源
        if self.referer:
            h["HTTP-Referer"] = self.referer
        if self.app_name:
            h["X-Title"] = self.app_name
        return h

    def decide(self, messages: list[dict], runtime: Runtime) -> Decision:
        from ..net import new_client

        if not self.api_key:
            raise RuntimeError("未配置 API Key：请设置环境变量 CIVIL_QA_API_KEY 或写入 .env")

        deadline_ts = consultation.earlier_deadline(float(getattr(runtime, "deadline_ts", 0.0) or 0.0))
        if deadline_ts and time.time() >= deadline_ts:
            return Decision(
                "", {}, "", valid=False,
                error="deadline_exceeded: 总耗时超过 wall_time 上限",
                transport_error=True,
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "top_p": self.top_p,
            "max_tokens": self.max_tokens,
        }
        # reasoning 是 OpenRouter 的私有参数；NVIDIA / DeepSeek 直连端点不认这个字段，
        # 原样发送会 400。按端点判断，而不是只看配置开关。
        if self.reasoning and "openrouter" in self.base_url:
            payload["reasoning"] = {"enabled": True}

        # 关掉推理型模型的「思考」段。默认不发该字段 → 请求体与改动前逐位一致。
        #
        # 2026-12-14：nemotron-3.x 的 reasoning_content 与 content 一起占用 wall clock，
        # 而本循环每轮只需要一段几十字符的 JSON。实测同一请求 content 不变、
        # reasoning 1700→0、2.5s→1.2s；3 轮问答因此从 295s 回落到安全区间。
        # 注意 `reasoning_effort` 在 NVIDIA 端点**无效**（实测 reasoning 仍 197–1113 字符），
        # 只有 chat_template_kwargs 这一条路能真正关掉。
        if self.disable_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        # 结构化输出：要求端点把输出约束为合法 JSON。
        #
        # 为什么需要（2026-11-15 实测，reports/预注册-JSON模式-2026-11-15.md）：
        # 2688 条语料的全量 100 题跑批里，`decision` 非法率 15.24%（41/269），错误形态
        # 只有 `Expecting ',' delimiter` 两类；触发 `gate:protocol_failure` 16 次（旧基线
        # 8 次），16 题因此降级不给答案，completion 0.84→0.75。
        #
        # 同题同 temperature=0.9 各采 3 次的对照（决定性的那一个）：
        #   无 response_format（本改动前的生产配置）  合法 0/3
        #   {"type": "json_object"}                  合法 3/3
        #   带 strict 的 json_schema                  合法 3/3
        # 即根因不是「模型不会写 JSON」，而是**从未向端点声明必须输出 JSON**。
        #
        # 为什么先用 json_object 而非 json_schema：前者只要求「是合法 JSON」，不改输出
        # 的结构语义，与现有 parse_decision 完全兼容；后者会把 tool 枚举与 args 结构一起
        # 约束，required 语义可能迫使模型在检索阶段也填 answer，属语义变更，需独立验证。
        #
        # 默认关闭：不设该字段时请求体与改动前逐位一致（守卫见
        # tests/test_json_mode.py::test_off_payload_is_bit_identical）。
        if json_mode():
            payload["response_format"] = {"type": "json_object"}

        url = f"{self.base_url}/chat/completions"
        last_err = ""
        retryable = {408, 409, 425, 429, 500, 502, 503, 504}

        for attempt in range(self.max_retries):
            checkpoint()
            call_timeout = self.timeout_s
            if deadline_ts:
                remaining = deadline_ts - time.time()
                if remaining <= 0:
                    return Decision(
                        "", {}, "", valid=False,
                        error="deadline_exceeded: 总耗时超过 wall_time 上限",
                        transport_error=True,
                    )
                call_timeout = min(self.timeout_s, remaining)
                if not consultation.enabled("deadline"):
                    call_timeout = max(0.5, call_timeout)
            try:
                # 每次尝试都单独记录：重试本身就是要观测的对象，
                # 只记最后一次会丢掉「前两次为什么失败」。
                with external_call(
                    "chat.completions",
                    "generation",
                    provider=self.provider,
                    model=payload["model"],
                    endpoint=url,
                    method="POST",
                    request=payload,
                    meta={"attempt": attempt + 1},
                ) as call:
                    if consultation.enabled("deadline"):
                        call_timeout = consultation.bounded(call_timeout, deadline_ts)
                    with new_client(call_timeout) as client:
                        r = client.post(
                            url, headers=self._headers(), json=payload, **consultation.post_timeout(call_timeout, deadline_ts)
                        )
                    data = None
                    error_text = ""
                    if r.status_code >= 400:
                        try:
                            error_text = r.text or ""
                        except Exception:  # pragma: no cover - 异常响应对象
                            error_text = ""
                        call.respond(
                            status_code=r.status_code,
                            body=error_text[:4000],
                            error=f"HTTP {r.status_code}",
                        )
                    else:
                        try:
                            data = r.json()
                        except Exception:
                            data = None
                        call.respond(status_code=r.status_code, body=data if data is not None else "")

                if r.status_code in retryable:
                    wait = self._retry_after(r) or min(2 ** (attempt + 1), 12)
                    last_err = f"HTTP {r.status_code}: {error_text[:160]}"
                    if attempt < self.max_retries - 1:
                        if deadline_ts:
                            remaining = deadline_ts - time.time()
                            if remaining <= 0:
                                return Decision(
                                    "", {}, "", valid=False,
                                    error="deadline_exceeded: 总耗时超过 wall_time 上限",
                                    transport_error=True,
                                )
                            wait = min(wait, remaining)
                        wait_retry(wait)
                    continue

                if r.status_code >= 400:
                    return Decision(
                        "", {}, "", valid=False,
                        error=f"HTTP {r.status_code}: {error_text[:300]}",
                        # 4xx（非 retryable）多半是鉴权/参数错，属传输层失败；
                        # 关键是要与「模型写了非法 JSON」区分开，见 Decision.transport_error
                        transport_error=True,
                    )

                if not isinstance(data, dict):
                    raise RuntimeError("响应非 JSON")
                choices = data.get("choices") or []
                if not choices:
                    last_err = f"响应缺少 choices: {str(data)[:200]}"
                    continue
                msg = choices[0].get("message") or {}
                content = msg.get("content") or ""
                # 上游输出异常之一：`content` 不是字符串。
                # 部分端点（多模态/新版 OpenAI 兼容层）会把正文给成
                # `[{"type":"text","text":"..."}]`。旧实现直接 `content.strip()`
                # 抛 AttributeError，被下面的 `except Exception` 吞成
                # `模型调用失败: AttributeError…` 并标 `transport_error=True` ——
                # 归因落到「传输层故障」，重试 3 次后判 `transport_failure` 降级，
                # 而模型其实**完整答对了**。这里做形状归一：能取到文本就照常解析。
                if isinstance(content, list):
                    parts = []
                    for part in content:
                        if isinstance(part, str):
                            parts.append(part)
                        elif isinstance(part, dict):
                            text = part.get("text") or part.get("content")
                            if isinstance(text, str):
                                parts.append(text)
                    content = "".join(parts)
                if not isinstance(content, str):
                    return Decision(
                        "",
                        {},
                        "",
                        valid=False,
                        error=f"上游正文不是字符串（{type(content).__name__}）",
                        error_kind="upstream",
                    )
                if not content.strip():
                    # 免费模型偶发只返回思维链、正文为空；明确报错好过静默重试
                    reason = choices[0].get("finish_reason") or "unknown"
                    # 关键区分：finish_reason=length 属「输出预算被思维链吃光」，
                    # 不是模型不遵守协议。此时扩容重试，别把一次截断记成一次
                    # 协议失败——后者会白烧一整轮循环预算（8 轮很容易耗尽）。
                    if reason == "length" and payload["max_tokens"] < self.max_tokens_cap and attempt < self.max_retries - 1:
                        payload["max_tokens"] = min(payload["max_tokens"] * 2, self.max_tokens_cap)
                        last_err = f"输出预算不足（finish_reason=length），已扩至 {payload['max_tokens']} 重试"
                        continue
                    return Decision(
                        "",
                        {},
                        "",
                        valid=False,
                        error=f"模型返回空正文（finish_reason={reason}）",
                        error_kind="empty",
                    )

                # 把轮次传给解析层：直通（默认关）只在第 2 轮起生效——
                # 首轮的硬约束是「先交检索计划」。`Runtime.turn` 缺省 0，
                # 取 max(1, ...) 保证既有调用形态行为不变。
                d = parse_decision(content, turn=max(1, int(getattr(runtime, "turn", 0) or 0)))
                details = msg.get("reasoning_details")
                if details:
                    d.reasoning_details = details
                usage = data.get("usage") or {}
                d.args["_prompt_tokens"] = usage.get("prompt_tokens", 0)
                d.args["_completion_tokens"] = usage.get("completion_tokens", 0)
                return d
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001
                last_err = f"{type(e).__name__}: {e}"
                if attempt < self.max_retries - 1:
                    wait = min(2 ** (attempt + 1), 8)
                    if deadline_ts:
                        remaining = deadline_ts - time.time()
                        if remaining <= 0:
                            return Decision(
                                "", {}, "", valid=False,
                                error="deadline_exceeded: 总耗时超过 wall_time 上限",
                                transport_error=True,
                            )
                        wait = min(wait, remaining)
                    wait_retry(wait)

        return Decision("", {}, "", valid=False, error=f"模型调用失败: {last_err}",
                        transport_error=True)

    @staticmethod
    def _retry_after(resp) -> float | None:
        raw = resp.headers.get("retry-after")
        if not raw:
            return None
        try:
            return min(float(raw), 20.0)
        except ValueError:
            return None


class FakeDriver:
    """脚本化假模型：行为由 mode 决定，用于不依赖 API 的端到端验证。"""

    def __init__(self, mode: str = "normal") -> None:
        self.mode = mode
        self.turn = 0
        self._patched = False
        self._planned = False

    def decide(self, messages: list[dict], runtime: Runtime) -> Decision:
        t = self.turn
        self.turn += 1
        q = runtime.question

        if self.mode == "protocol_error" and not self._patched:
            self._patched = True
            return Decision("", {}, "我觉得应该先查一下合同法", valid=False, error="非 JSON 输出")

        if self.mode == "smalltalk":
            return Decision("submit_answer", {"answer": "我是民事法律智能问答助手，可以基于《民法典》条文回答婚姻家事、合同、侵权等民事问题。"}, "")

        # 第一轮：先"违规拒答"的剧本，用来验证「未检索不得声称无答案」
        if t == 0:
            if self.mode == "no_answer":
                return Decision("submit_answer", {"answer": "抱歉，我无法回答这个问题。"}, "")
            self._planned = True
            return Decision("submit_plan", {"queries": self._queries(q)}, "")

        # 尚未提交过计划（首轮被协议纠偏或被打回）-> 补交计划
        if not self._planned:
            self._planned = True
            return Decision("submit_plan", {"queries": self._queries(q)}, "")

        if self.mode == "loop":
            return Decision("search_knowledge", {"query": q}, "")

        # 取分数最高的证据，而不是条号最小的（后者会挑中不相关条文）
        ids = [e.id for e in sorted(runtime.evidence.items.values(), key=lambda x: -x.score)]

        if self.mode == "fabricate":
            return Decision(
                "submit_answer",
                {"answer": "根据《民法典》第9999条规定，该行为应当承担违约责任。<ref id=\"《民法典》#第9999条\"/>"},
                "",
            )

        # 「作答被打回重试」剧本：模型已经检索到证据，但答案故意漏掉引用，
        # 于是 verify 反复打回、模型反复重写 —— 这正是真实 24 题里 T09/T15/T16 的形态。
        #
        # 存在的意义：`idle_loop` 门控若把「提交答案」也算作空转，这几题会被误杀
        # （实测 v2 复跑时确实发生：三题从 passed 变成 degraded，checks=['gate:idle_loop']）。
        # 本剧本让该回归在单测层面即可复现。
        #
        # 关键：被打回后**继续交零引用答案**（不返回检索分支），这样轮数会累积到足以
        # 触发 idle_loop（阈值 3），而不是先被 verify_max_retries 挡掉 ——
        # 否则两种终止条件临界，测试会在重试耗尽时通过，从而根本测不到 idle 误杀。
        if self.mode == "review_reject":
            self._rejects = getattr(self, "_rejects", 0) + 1
            return Decision(
                "submit_answer",
                {"answer": "根据上述条文，你的问题可以主张相应权利。"},  # 故意零引用
                "",
            )

        # 交替剧本：2 次非法输出（走 `_idle` 累加），再 1 次合法作答（应清零 idle）。
        #
        # 这是**唯一能真正复现 idle_loop 误杀的形态**：只交非法答案的剧本不会触发
        # `_idle()`，`idle_rounds` 恒为 0，测不到门控；必须让两条路径交替出现。
        # 真实 24 题里 T09/T15/T16 正是「检索成功 → 反复被打回重写」，
        # 期间夹杂协议纠偏（非法输出），于是 idle 计数一路累积到阈值被腰斩。
        if self.mode == "idle_vs_submit":
            n = getattr(self, "_n", 0)
            self._n = n + 1
            if n % 3 < 2:
                return Decision("", {}, "我再看一下条文", valid=False, error="非 JSON 输出")
            return Decision(
                "submit_answer", {"answer": "根据上述条文，可以主张相应权利。"}, ""
            )

        if self.mode == "no_citation_then_search":
            # 首次零引用被打回 -> 之后补检索 -> 正常作答（验证 no_citation 补救路径）
            self._rejects = getattr(self, "_rejects", 0) + 1
            if self._rejects == 1:
                return Decision(
                    "submit_answer", {"answer": "根据条文，可以主张相应权利。"}, ""
                )
            return Decision("submit_plan", {"queries": self._queries(q)}, "")

        if self.mode == "dangling":
            return Decision(
                "submit_answer",
                {"answer": "依据<ref id=\"《民法典》#第1条\"/>，当事人可以主张相应权利。"},
                "",
            )

        if self.mode == "repealed":
            return Decision(
                "submit_answer",
                {"answer": "根据《合同法》第107条规定，违约方应当承担继续履行、采取补救措施或者赔偿损失等违约责任。"},
                "",
            )

        if not ids:
            return Decision("submit_answer", {"answer": "现有语料中未找到可支撑该问题的条文。"}, "")

        # 抽取式作答：直接引用得分最高条文的原文首句，避免"假答案"看起来像真答案
        top = sorted(runtime.evidence.items.values(), key=lambda x: -x.score)
        main = top[0].text.strip()
        cut = main[:140]
        for sep in ("。", "；"):
            idx = cut.find(sep)
            if idx > 20:
                cut = cut[: idx + 1]
                break
        refs = "".join(f'<ref id="{e.id}"/>' for e in top[:2])
        answer = (
            f"依据{refs}：{cut}\n\n"
            "结合你的问题，可对照上述条文的适用条件判断自身情况；"
            "若事实与条文不完全对应，建议补充合同约定、时间与金额等细节后再问一次。"
        )
        return Decision("submit_answer", {"answer": answer}, "")

    @staticmethod
    def _queries(q: str) -> list[str]:
        """模拟一个会做查询改写的模型：原问句 + 法言法语改写。"""
        base = q.strip("？?。 ")
        if not base:
            return ["民事法律 相关规定"]
        return [base]


def build_driver(cfg) -> Driver:
    # FC 通道按 CIVIL_QA_FC 开关套在外层：未启用时原样返回，行为与改动前逐位一致。
    # 延迟 import 避免 fc <-> driver 的循环依赖。
    from .fc import maybe_wrap

    if cfg.llm.provider == "fake":
        return maybe_wrap(FakeDriver(mode=getattr(cfg.llm, "fake_mode", "normal")))
    # api_style == "gemini" 时走 Google Interactions API 适配器。
    # 默认值是 "openai"，所以**不显式选 gemini 时这条路不会被走到**——
    # 这是「新增行为默认不影响既有行为」的落点（守卫见 tests/test_provider_profiles.py）。
    if str(getattr(cfg.llm, "api_style", "openai")).strip().lower() == "gemini":
        # 延迟 import：gemini 模块只在真的要用时加载，避免给非 gemini 路径增加
        # 启动开销，也避免潜在的循环依赖（与 fc 的延迟 import 同理）。
        from .gemini import GeminiDriver

        return maybe_wrap(
            GeminiDriver(
                base_url=cfg.llm.base_url,
                model=cfg.llm.model,
                api_key=cfg.llm.api_key,
                temperature=cfg.llm.temperature,
                top_p=getattr(cfg.llm, "top_p", 0.95),
                timeout_s=cfg.llm.timeout_s,
                max_output_tokens=getattr(cfg.llm, "max_tokens", 8192),
                context_window=getattr(cfg.llm, "context_window", 1_000_000),
            )
        )
    return maybe_wrap(
        OpenAIDriver(
            base_url=cfg.llm.base_url,
            model=cfg.llm.model,
            api_key=cfg.llm.api_key,
            temperature=cfg.llm.temperature,
            top_p=getattr(cfg.llm, "top_p", 0.95),
            timeout_s=cfg.llm.timeout_s,
            reasoning=getattr(cfg.llm, "reasoning", False),
            disable_thinking=getattr(cfg.llm, "disable_thinking", False),
            referer=getattr(cfg.llm, "referer", ""),
            app_name=getattr(cfg.llm, "app_name", ""),
            max_retries=getattr(cfg.llm, "max_retries", 3),
            max_tokens=getattr(cfg.llm, "max_tokens", 16384),
            max_tokens_cap=getattr(cfg.llm, "max_tokens_cap", 65536),
        )
    )
