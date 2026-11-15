# -*- coding: utf-8 -*-
"""FC 决策回填历史必须用原生 tool_calls 形态，不能用 JSON 文本。

背景（2026-11-15 v9 冒烟实测，reports/FC诊断-2026-11-15.md §8）
----------------------------------------------------------------
v9 提示词已经把「## 输出格式」的 JSON 示例删掉，turn 1 的 FC 成功率因此从 0 变成
16/17（94%）。但冒烟里 turn 1 之后急剧退化：turn 2 是 6/17，**turn 3 起 0/17
全灭**（50 次决策里 22 次 `fc_ok=True`）。

根因不在提示词，在**历史回填**：`assistant_message` 原来把 `decision.raw` 当
assistant content 回填，而 FC 成功的决策 `raw` **也是 JSON 串**（工具参数）。
于是每一轮历史里都重新出现一个「用 JSON 说话」的范例，模型就继承了这个范式。
同题同端点三形态对照：

  - assistant content = JSON 文本      -> stop,   0 tool_calls
  - assistant content = 自然语言       -> tool_calls, 1
  - assistant = 原生 tool_calls        -> tool_calls, 1

修法：`Decision.native_call` 标记来源，`assistant_message` 对它输出 tool_calls 形态。
JSON 路径（`native_call=False`）的行为**逐位不变**。
"""
from __future__ import annotations

import json

from app.loop.protocol import Decision, assistant_message


def _fc_decision() -> Decision:
    return Decision(
        "submit_plan",
        {"queries": ["请求权基础", "构成要件"]},
        raw='{"queries": ["请求权基础", "构成要件"]}',
        native_call=True,
    )


def test_native_call_is_rendered_as_tool_calls() -> None:
    """FC 成功 -> tool_calls 形态，且 content 不能带原始 JSON 文本。"""
    msg = assistant_message(_fc_decision())
    assert msg["role"] == "assistant"
    assert "tool_calls" in msg, "FC 决策必须回填成工具调用形态"
    assert len(msg["tool_calls"]) == 1
    call = msg["tool_calls"][0]
    assert call["type"] == "function"
    assert call["function"]["name"] == "submit_plan"
    # arguments 必须是可解析的 JSON 串（OpenAI 协议要求 string）
    assert isinstance(call["function"]["arguments"], str)
    assert json.loads(call["function"]["arguments"])["queries"][0] == "请求权基础"


def test_native_call_never_leaks_raw_json_into_content() -> None:
    """反事实核心：content 里出现 raw 的 JSON 文本就会重建「用 JSON 说话」的范例。"""
    d = _fc_decision()
    msg = assistant_message(d)
    content = msg.get("content")
    assert content is None, "工具调用形态的 content 必须为空，不能是 JSON 文本"
    assert d.raw not in json.dumps(msg.get("content"), ensure_ascii=False)


def test_json_path_history_is_bit_identical() -> None:
    """JSON 路径行为不得改变：仍是 content=raw。"""
    d = Decision("submit_answer", {"answer": "x"}, raw='{"tool": "submit_answer"}')
    assert d.native_call is False, "默认必须是 JSON 路径，不能把 FC 形态变成默认"
    msg = assistant_message(d)
    assert msg == {"role": "assistant", "content": '{"tool": "submit_answer"}'}
    assert "tool_calls" not in msg


def test_reasoning_details_still_forwarded_on_json_path() -> None:
    """JSON 路径原有的 reasoning_details 透传不能被顺手丢掉。"""
    d = Decision("submit_answer", {"answer": "x"}, raw="{}", reasoning_details=[{"t": 1}])
    msg = assistant_message(d)
    assert msg["reasoning_details"] == [{"t": 1}]


def test_default_decision_is_not_native() -> None:
    """守死默认值：任何未显式标记的 Decision 都走 JSON 形态。"""
    assert Decision("submit_plan").native_call is False
