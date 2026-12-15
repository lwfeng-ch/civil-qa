# -*- coding: utf-8 -*-
"""v17（深度回答契约）回归守卫：历史快照只读、单变量 diff、默认 v5 不变。"""
from __future__ import annotations

from app.loop.protocol import (
    PROMPTS,
    PROMPT_V5,
    PROMPT_V16,
    PROMPT_V17,
    PROMPT_VERSION,
    build_system_prompt,
)

_MARKERS = (
    "深度回答契约",
    "结论先行且可执行",
    "先定主体与法律关系",
    "按要件对照事实",
    "引用精确且必要",
    "写明限制与后果",
    "给举证与行动路径",
    "列出待确认事实",
    "刑民交叉或部分超范围",
)


def test_v17_registered_and_renders():
    assert "v17" in PROMPTS
    text = build_system_prompt("v17")
    assert "{{TOOLS}}" not in text
    for marker in _MARKERS:
        assert marker in text, marker
    assert "submit_answer" in text


def test_v17_is_pure_increment_over_v5():
    assert len(PROMPT_V17) > len(PROMPT_V5)
    for block in PROMPT_V5.split("\n\n"):
        b = block.strip()
        if len(b) < 12:
            continue
        assert b in PROMPT_V17, f"v17 改动了 v5 的既有段落：{b[:40]}…"


def test_v17_minimal_not_bloated():
    added = len(PROMPT_V17) - len(PROMPT_V5)
    assert 0 < added < 1500, added


def test_history_versions_untouched_by_v17():
    for v in ("v4", "v5", "v15", "v16"):
        assert "深度回答契约" not in PROMPTS[v], v
        assert "五之十一" not in PROMPTS[v], v


def test_default_prompt_unchanged(monkeypatch):
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    assert PROMPT_VERSION == "v5"
    assert build_system_prompt() == build_system_prompt("v5")


def test_explicit_v17_selectable(monkeypatch):
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v17")
    assert "深度回答契约" in build_system_prompt()


def test_v16_remains_intact():
    assert PROMPT_V16 != PROMPT_V17
    assert "主体先定" in PROMPT_V16
    assert "主体先定" not in PROMPT_V17
