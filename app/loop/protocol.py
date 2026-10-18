"""消息协议：工具白名单、系统提示词、决策解析与观察回填。

模型在循环中只有两个权力：规划检索（submit_plan / search_knowledge）与提交答案
（submit_answer）。检索由系统代执行，模型不能伪造检索结果。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

TOOLS = {
    "submit_plan": {
        "desc": "提交本轮检索计划。第一轮必须调用，1-4 条互不相同的查询。",
        "args": {"queries": "字符串数组，每项一条检索查询，长度 1-4"},
    },
    "search_knowledge": {
        "desc": "补充检索。可换用同义词、法言法语或补充新角度。",
        "args": {"query": "字符串，单条检索查询"},
    },
    "submit_answer": {
        "desc": "提交最终答案。这是唯一的文字出口，提交后进入确定性验收。",
        "args": {"answer": "字符串，答案正文，引用须写成 <ref id=\"《民法典》#第577条\"/>"},
    },
}

SYSTEM_PROMPT = """你是「民事法律智能问答系统」中的检索规划与作答模块。你只能做两件事：规划检索、提交答案。

## 硬性规则
1. 第一轮必须调用 submit_plan，给出 1-4 条互不相同的检索查询；不得跳过直接作答。
2. 检索由系统代执行，你无法直接访问数据库。严禁在答案中虚构未出现在证据中的条文。
3. 每条规范性论断都要挂引用，格式严格为：<ref id="《民法典》#第577条"/>
4. 答案中凡出现「《某法》第N条」的表述，该条必须真实存在于现行有效文本，且必须在你收到的证据中。
5. 证据不足时，直接说明「现有语料中未找到依据」并说明已检索范围，不要编造条文号，不要用已废止的法律（如《合同法》《婚姻法》）作为现行依据。
6. 金额、期限、比例等数值必须与被引条文原文一致，不得自行换算后当作原文。
7. 每次只输出一个 JSON 对象，不要输出解释性文字、不要使用 Markdown 代码块以外的内容。

## 可用工具
{tools}

## 输出格式
{{"tool": "工具名", "args": {{...}}}}

## 作答风格
先给结论，再分点说明法律依据；语言清楚克制，面向没有法律背景的普通人。"""


@dataclass
class Decision:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    raw: str = ""
    valid: bool = True
    error: str = ""

    @property
    def queries(self) -> list[str]:
        q = self.args.get("queries")
        if isinstance(q, list):
            return [str(x).strip() for x in q if str(x).strip()]
        if isinstance(q, str) and q.strip():
            return [q.strip()]
        return []

    @property
    def query(self) -> str:
        return str(self.args.get("query", "")).strip()

    @property
    def answer(self) -> str:
        return str(self.args.get("answer", ""))


def build_system_prompt() -> str:
    lines = []
    for name, spec in TOOLS.items():
        args = "; ".join(f"{k}: {v}" for k, v in spec["args"].items())
        lines.append(f"- {name}({args})：{spec['desc']}")
    return SYSTEM_PROMPT.format(tools="\n".join(lines))


_JSON_RE = re.compile(r"\{[\s\S]*\}")


def parse_decision(text: str) -> Decision:
    """解析模型输出。非法输出不抛异常，交由协议层纠偏。"""
    raw = (text or "").strip()
    if not raw:
        return Decision("", {}, raw, valid=False, error="空响应")

    candidate = raw
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if fence:
        candidate = fence.group(1).strip()
    if not candidate.startswith("{"):
        m = _JSON_RE.search(candidate)
        if m:
            candidate = m.group(0)

    try:
        obj = json.loads(candidate)
    except json.JSONDecodeError as e:
        return Decision("", {}, raw, valid=False, error=f"JSON 解析失败: {e}")

    if not isinstance(obj, dict):
        return Decision("", {}, raw, valid=False, error="顶层不是 JSON 对象")
    tool = str(obj.get("tool") or obj.get("action") or "").strip()
    args = obj.get("args")
    if args is None:
        args = {k: v for k, v in obj.items() if k not in {"tool", "action"}}
    if not isinstance(args, dict):
        return Decision(tool, {}, raw, valid=False, error="args 不是对象")
    if tool not in TOOLS:
        return Decision(tool, args, raw, valid=False, error=f"未知工具: {tool!r}")
    return Decision(tool, args, raw)


def observation_payload(results: list[dict], new_count: int, total: int) -> str:
    head = f"［检索结果］本轮新增 {new_count} 条，证据池累计 {total} 条。"
    blocks = []
    for r in results:
        blocks.append(
            f'<evidence id="{r["id"]}">\n{r["text"]}\n</evidence>'
        )
    return head + "\n" + "\n".join(blocks)


def protocol_error_message(error: str) -> str:
    return (
        f"［协议纠偏］你的上次输出无法解析：{error}。\n"
        "请只输出一个 JSON 对象，形如：\n"
        '{"tool": "submit_plan", "args": {"queries": ["查询1", "查询2"]}}\n'
        "可用工具仅有 submit_plan、search_knowledge、submit_answer。"
    )
