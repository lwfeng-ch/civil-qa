# -*- coding: utf-8 -*-
'''v10（生成纪律）的回归守卫。

三条硬边界（违反其一即返工）：
1. PROMPT_VERSION 默认仍是 v4，v10 只能由 CIVIL_QA_PROMPT=v10 显式选择；
2. v1–v9 是不可改的历史快照，一个字符都不许动；
3. v10 由 v4 派生（不是由 v9 派生），只增加一节，不重写既有小节。

反事实：若把默认版本改成 v10，test_default_version_is_still_v4 立刻变红。
'''
from __future__ import annotations

import inspect

from app.loop import protocol
from app.loop.protocol import (
    PROMPTS,
    PROMPT_V1,
    PROMPT_V2,
    PROMPT_V3,
    PROMPT_V4,
    PROMPT_V9,
    PROMPT_V10,
    build_system_prompt,
    tools_block,
)

V10_MARKERS = (
    '## 五之四、生成纪律（v10 新增）',
    'answer_type',
    'required_points',
    'unknown_facts',
    '明确结论 → 法律依据 → 适用分析 → 责任后果 → 例外与限制',
    '必须正面回答被问的法律定性',
    '要点缺失优先定向补答',
)


def test_v10_is_registered():
    assert 'v10' in PROMPTS
    assert len(PROMPTS) == 10
    assert PROMPT_V1 and PROMPT_V2 and PROMPT_V3


def test_default_version_is_still_v4(monkeypatch):
    monkeypatch.delenv('CIVIL_QA_PROMPT', raising=False)
    assert protocol.current_version() == 'v4'
    assert build_system_prompt() == PROMPT_V4.replace('{{TOOLS}}', tools_block('v4'))


def test_default_version_in_source_is_v4():
    src = inspect.getsource(protocol)
    assert 'os.getenv("CIVIL_QA_PROMPT", "v4")' in src


def test_v10_requires_explicit_selection(monkeypatch):
    monkeypatch.delenv('CIVIL_QA_PROMPT', raising=False)
    assert '## 五之四、生成纪律' not in build_system_prompt()
    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v10')
    assert '## 五之四、生成纪律' in build_system_prompt()


def test_v10_markers_present(monkeypatch):
    text = build_system_prompt('v10')
    for marker in V10_MARKERS:
        assert marker in text, marker


def test_v10_is_incremental_over_v4():
    assert len(PROMPT_V10) > len(PROMPT_V4)
    for block in PROMPT_V4.split('\n\n'):
        b = block.strip()
        if len(b) < 12:
            continue
        assert b in PROMPT_V10, f'v10 改动了 v4 的既有段落：{b[:40]}'


def test_history_versions_untouched():
    for version in ('v1', 'v2', 'v3', 'v4', 'v5', 'v6', 'v7', 'v8', 'v9'):
        assert '## 五之四、生成纪律' not in PROMPTS[version], version
    assert '## 输出格式' not in PROMPT_V9
    assert '## 输出格式' in PROMPT_V4


def test_v10_renders_tools_placeholder_only(monkeypatch):
    text = build_system_prompt('v10')
    assert '{{TOOLS}}' not in text
    assert 'submit_plan' in text
    assert 'submit_answer' in text


def test_v10_keeps_reference_cap_wording():
    assert '一条答案最多引 6 条' in PROMPT_V10
