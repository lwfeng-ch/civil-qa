"""v9（FC 专用最终版）的回归守卫（2026-11-15）。

对应 reports/FC诊断-2026-11-15.md §8 的分段消融结论：
  压制 tool_calls 的**不是**那句「每次只输出一个 JSON 对象」（v8 已删，仍 0 个
  tool_calls），而是「## 输出格式」后面的 JSON 示例行 `{"tool": "工具名", ...}`。
  把这一节删掉、其余原样保留，tool_calls 立刻出现（n_tool_calls=1）；
  而把工具清单压成紧凑一行**无效**（仍 0）——所以不是「提示词太长」。

本文件钉住五件事：
  1. v9 已注册，且 `## 输出格式` 在 v9 里计数为 0；
  2. v8（以及 v2–v7）是历史快照，那一节**必须仍在**（不许被顺手改掉）；
  3. v9 是 v8 的严格子集（只删不增），不是重写；
  4. `PROMPT_VERSION` 默认仍是 v4；
  5. 显式 `CIVIL_QA_PROMPT` 仍然优先（诊断复现要能钉住 v5/v6/v8）。
"""
from __future__ import annotations

from app.loop import fc
from app.loop.protocol import PROMPTS, PROMPT_VERSION, build_system_prompt


# ---------------- 1. 注册与「示例已删」 ----------------


def test_v9_is_registered():
    assert "v9" in PROMPTS


def test_v9_drops_output_format_section():
    text = build_system_prompt("v9")
    assert "## 输出格式" not in text, "v9 必须删掉「## 输出格式」一节，否则模型仍会照示例写 JSON 文本"
    # 只断言「**独立**的 JSON 示例行」已删，不强求整串消失。
    #
    # 依据（分段消融，reports/FC诊断-2026-11-15.md §8）：消融里真正验过的变体用的是
    # 同一个行过滤函数，它同样保留了 `_FC_FIRST_CLAUSE` 里那句**行内**示例
    # （"…此时按 {\"tool\": \"工具名\", \"args\": {...}} 输出单个 JSON 对象。"），
    # 而实测 n_tool_calls=1。所以「藏在句子里的行内提及」不压制工具调用，
    # 压制的是「单独占一行的 ## 输出格式 示例」。第一版守卫写成整串 not in，先红了——
    # 那是守卫过严，不是语料或代码缺陷。
    stray = [ln for ln in text.splitlines() if ln.strip().startswith('{"tool"')]
    assert not stray, f"v9 仍残留独立的 JSON 示例行：{stray[:2]}"


def test_v9_still_forbids_json_text_answer():
    """删的是示例，不是「该用工具」这个要求。"""
    text = build_system_prompt("v9")
    assert "原生工具调用" in text
    assert "必须用工具调用提交决策" in text


def test_history_versions_keep_output_format_section():
    """v2–v8 是不可改的历史快照。"""
    for v in ("v2", "v4", "v5", "v6", "v7", "v8"):
        assert "## 输出格式" in build_system_prompt(v), v


# ---------------- 2. v9 是 v8 的严格子集 ----------------


def test_v9_is_a_strict_subset_of_v8():
    """只删行、不新增：消融里验的是这个变体，落地的也必须是它。"""
    v8_lines = [ln for ln in build_system_prompt("v8").splitlines() if ln.strip()]
    v9_lines = [ln for ln in build_system_prompt("v9").splitlines() if ln.strip()]
    assert len(v9_lines) < len(v8_lines), "v9 应比 v8 短（删掉了示例行）"
    missing = {ln for ln in v9_lines} - {ln for ln in v8_lines}
    assert not missing, f"v9 出现了 v8 里没有的行：{sorted(missing)[:3]}（不是纯删除）"


def test_v9_keeps_tools_rendered():
    text = build_system_prompt("v9")
    assert "{{TOOLS}}" not in text
    for name in ("submit_plan", "search_knowledge", "submit_answer"):
        assert name in text


# ---------------- 3. 默认值与版本选择 ----------------


def test_default_prompt_version_unchanged():
    assert PROMPT_VERSION == "v4", "默认版本改了会污染所有历史对照，v9 只由 FC 通道按需启用"


def test_explicit_prompt_version_wins(monkeypatch):
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v8")
    assert fc.activate_prompt() == "v8"
