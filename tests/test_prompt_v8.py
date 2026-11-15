"""v8（FC 专用提示词）的回归守卫（2026-11-15）。

对应 reports/FC诊断-2026-11-15.md 的根因：v1–v7 正文都含「每次只输出一个 JSON 对象」，
`tool_choice=auto` 下模型服从这条**文本**约束、把决策写成 JSON 字符串，38/38 次决策
没有 tool_calls（fc_ok=0）。v8 的做法是**换提示词**而不是强制 `tool_choice=required`
（后者能把非法率归零，但 13/13 题 give_up、token 翻倍）。

本文件钉住四件事：
  1. v8 已注册，且 JSON-only 那条约束在 v8 里计数为 0；
  2. v2/v4/v5/v6/v7 是历史快照，那条约束**必须仍是 1 次**（不许被顺手改掉）；
  3. v8 保留了 JSON 回退格式与工具清单渲染（否则回退路径会失明）；
  4. `PROMPT_VERSION` 默认仍是 v4，v8 只由 FC 通道按需启用。
"""
from __future__ import annotations

from app.loop import fc
from app.loop.protocol import PROMPTS, PROMPT_VERSION, build_system_prompt

#: v2 起沿用的那一句（v1 措辞不同，故不在断言范围内）。
JSON_ONLY = "1. 每次只输出一个 JSON 对象，不要解释、不要前后缀、不要 Markdown 代码块。"


# ---------------- 1. 注册与约束替换 ----------------


def test_v8_is_registered():
    assert "v8" in PROMPTS


def test_v8_drops_json_only_constraint():
    assert build_system_prompt("v8").count(JSON_ONLY) == 0, "v8 必须去掉 JSON-only 硬约束，否则 FC 在 auto 下仍拿不到 tool_calls"


def test_v8_asks_for_native_tool_calls():
    text = build_system_prompt("v8")
    assert "原生工具调用" in text
    assert "必须用工具调用提交决策" in text


def test_history_versions_keep_json_only_constraint():
    """v2–v7 是不可改的历史快照。"""
    for v in ("v2", "v4", "v5", "v6", "v7"):
        assert build_system_prompt(v).count(JSON_ONLY) == 1, v


def test_v8_keeps_json_fallback_format():
    """回退路径必须仍有格式说明，否则端点不支持 tools 时模型会失明。"""
    text = build_system_prompt("v8")
    assert '{"tool"' in text
    assert "自动回退到 JSON 协议" in text


def test_v8_renders_tools_placeholder():
    text = build_system_prompt("v8")
    assert "{{TOOLS}}" not in text
    for name in ("submit_plan", "search_knowledge", "submit_answer"):
        assert name in text


# ---------------- 2. 默认值不许漂 ----------------


def test_default_prompt_version_unchanged():
    assert PROMPT_VERSION == "v4", "默认版本改了会污染所有历史对照，v8 只由 FC 通道按需启用"


# ---------------- 3. FC 通道的版本选择 ----------------


def test_fc_activate_prefers_current_fc_version(monkeypatch):
    """FC 默认版本随 FC_PROMPT_VERSION 走；不钉死某个字符串，避免再出现
    「语义改了、守卫没跟上」（v8 那轮就是这条断言先红）。"""
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    assert fc.activate_prompt() == fc.FC_PROMPT_VERSION
    assert fc.FC_PROMPT_VERSION == "v9"


def test_explicit_prompt_version_wins(monkeypatch):
    """诊断复现要能钉住 v5/v6，activate_prompt 不许覆盖显式设置。"""
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v5")
    assert fc.activate_prompt() == "v5"
