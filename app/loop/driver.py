"""驱动层：把一次决策抽象为「输入消息 -> 一个工具调用」。

两种实现：
  - OpenAIDriver：OpenAI 兼容接口（DeepSeek / 通义 / vLLM 等），JSON 协议
  - FakeDriver：脚本化假模型，用于端到端测试与离线演示，不产生任何 API 成本

Function Calling 版本作为后续增强位（结构相同，仅替换 decide 的解析部分）。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Protocol

from ..corpus.cn_number import article_id
from .evidence import EvidencePool
from .protocol import Decision, parse_decision


@dataclass
class Runtime:
    """驱动层可读的运行态视图（只读，避免模型侧影响控制流）。"""

    question: str
    evidence: EvidencePool
    turn: int = 0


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
        timeout_s: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.temperature = temperature
        self.timeout_s = timeout_s

    def decide(self, messages: list[dict], runtime: Runtime) -> Decision:
        import httpx

        if not self.api_key:
            raise RuntimeError("未配置 API Key：请设置环境变量 CIVIL_QA_API_KEY 或 config.yaml llm.api_key")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": 1200,
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        url = f"{self.base_url}/chat/completions"

        last_err = ""
        for attempt in range(3):
            try:
                with httpx.Client(timeout=self.timeout_s) as client:
                    r = client.post(url, headers=headers, json=payload)
                    if r.status_code == 400:
                        # 部分端点不支持 response_format，降级重试一次
                        payload.pop("response_format", None)
                    r.raise_for_status()
                    data = r.json()
                content = data["choices"][0]["message"].get("content") or ""
                d = parse_decision(content)
                usage = data.get("usage") or {}
                d.args["_prompt_tokens"] = usage.get("prompt_tokens", 0)
                d.args["_completion_tokens"] = usage.get("completion_tokens", 0)
                return d
            except Exception as e:  # noqa: BLE001
                last_err = str(e)
                time.sleep(1.5 * (attempt + 1))
        return Decision("", {}, "", valid=False, error=f"模型调用失败: {last_err}")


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
    if cfg.llm.provider == "fake":
        return FakeDriver(mode=getattr(cfg.llm, "fake_mode", "normal"))
    return OpenAIDriver(
        base_url=cfg.llm.base_url,
        model=cfg.llm.model,
        api_key=cfg.llm.api_key,
        temperature=cfg.llm.temperature,
        timeout_s=cfg.llm.timeout_s,
    )
