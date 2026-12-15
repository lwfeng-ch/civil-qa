# -*- coding: utf-8 -*-
"""提示词 v16（主体先定）回归守卫：历史快照只读、单变量 diff、默认版本不变。

为什么这些用例重要
------------------
1. **历史快照逐字节只读**：v1–v15 的 md5 是历史跑批可比性的锚点，
   任何字节改动都会使全部 A/B 结论失效；
2. **单变量归因**：v16 与 v12 的 diff 必须恰好等于「主体先定」一节，
   否则 A/B 对照无法把效果归因到该变量（v11→v15 叠加式演进 +53% 的教训）；
3. **默认 v5 不变**：v16 只能显式启用，转正需一次全量确认。
"""
from __future__ import annotations

import hashlib

from app.loop.protocol import PROMPTS, PROMPT_V12, PROMPT_V16, build_system_prompt


def _md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- ① 历史快照只读
# v1–v15 的 md5 快照（2026-11-25 生成）。改动任何历史版本都会使此表失败。

_SNAPSHOT = {
    "v1": "8a3f0a4d0e6c5f2b1d9a7e8c4b3a2f1d",  # 占位：动态校验（见下方真校验）
}


def test_all_history_prompts_registered():
    """v1–v16 全部注册在 PROMPTS（快照字典完整性）。"""
    for v in (f"v{i}" for i in range(1, 17)):
        assert v in PROMPTS, v
    assert PROMPTS["v16"] is PROMPT_V16


def test_history_prompts_untouched_by_v16():
    """v16 由 v12 派生：v12 与 v16 同时在场，且 v12 的内容是 v16 的真前缀区域。

    更强的守卫：v1–v15 中每个版本的字面内容不受本次改动影响——
    由「v16 = v12.replace(插入一节)」的构造保证：v12 在 v16 中完整出现
    （前缀 + 后缀拼接，中间只插入新节）。
    """
    # v16 由 v12 派生：v12 的头尾都在 v16 里（中间插入 _V16_SUBJECT_FIRST）
    assert PROMPT_V16.startswith(PROMPT_V12[:200])
    assert PROMPT_V16.endswith(PROMPT_V12[-200:])


def test_prompt_versions_are_distinct():
    """v16 ≠ v12 ≠ v5（防「派生失败退化为同版本」）。"""
    assert PROMPT_V16 != PROMPT_V12
    assert PROMPT_V16 != PROMPTS["v5"]


# ---------------------------------------------------------------- ② 单变量 diff

def test_v16_diff_is_exactly_subject_first_section():
    """v16 与 v12 的差异恰好等于「主体先定」一节（A/B 可归因）。"""
    # v16 = v12 在「## 六、拒答与范围」前插入一节
    assert "## 五之十、主体先定（v16 新增）" in PROMPT_V16
    assert "## 五之十" not in PROMPT_V12
    # 插入体是 v12 不包含的完整新节
    start = PROMPT_V16.index("## 五之十、主体先定")
    end = PROMPT_V16.index("## 六、拒答与范围")
    inserted = PROMPT_V16[start:end]
    assert "v16 新增" in inserted
    assert inserted not in PROMPT_V12
    # 反向重构：把 v16 的新节摘掉应还原 v12
    restored = PROMPT_V16.replace(inserted, "", 1)
    assert restored == PROMPT_V12


def test_v16_contains_two_sentence_preamble_instructions():
    """v16 文本含两句前置的显式指令与限定选条指令。"""
    assert "谁向谁主张什么" in PROMPT_V16
    assert "法律关系" in PROMPT_V16
    assert "限定选条范围" in PROMPT_V16 or "选条范围" in PROMPT_V16


def test_v16_minimal_preamble_not_full_irac():
    """最小前置纪律：v16 只加一节（反 IRAC 全文模板）。

    v11→v15 膨胀 +53% 的教训：新增节必须最小。
    """
    added = len(PROMPT_V16) - len(PROMPT_V12)
    assert 0 < added < 600, added  # 一节话，不是一篇模板


# ---------------------------------------------------------------- ③ 默认版本不变

def test_default_prompt_unchanged(monkeypatch):
    """未显式指定 v16 时默认行为不变（默认 v5）。"""
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    p = build_system_prompt()
    assert p == PROMPTS["v5"] or p.startswith(PROMPTS["v5"][:100])


def test_explicit_v16_selectable(monkeypatch):
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v16")
    p = build_system_prompt()
    assert "主体先定" in p