"""v15（A1 引用段集中化）的契约守卫。

为什么需要这些断言
----------------
`docs/specs/优化方案与优先级-2026-11-24.md` 的 A1 方案要求「新增版本号、不改默认」：
默认版本一旦被无声改动，所有历史跑批的逐位可比性就没了（回退方式是显式
`CIVIL_QA_PROMPT=v4` 或 `v5`）。本文件只守**契约**——已注册、默认不变、
v1–v14 未被污染、v15 对 v5 是纯增量——**不测量质量**。
质量是否提升必须由固定题集的跑批指标（rounds/token/precision/recall/gold_cover）
前后对比证明，测试替代不了跑批。
"""
from __future__ import annotations

import os

from app.loop.protocol import (
    PROMPTS,
    PROMPT_VERSION,
    PROMPT_V5,
    PROMPT_V15,
    build_system_prompt,
)


def test_v15_registered_and_renders():
    assert "v15" in PROMPTS
    text = build_system_prompt("v15")
    assert "引用段集中化" in text
    assert "{{TOOLS}}" not in text, "占位符必须被真实工具列表替换"
    assert len(text) > len(PROMPT_V5), "纯增量应当比 v5 更长"


def test_v15_is_pure_increment_over_v5():
    """v15 只能**追加**：v5 的每一段都必须原样留在 v15 里，否则 A/B 无法归因。"""
    assert len(PROMPT_V15) > len(PROMPT_V5)
    for block in PROMPT_V5.split("\n\n"):
        b = block.strip()
        if len(b) < 12:
            continue
        assert b in PROMPT_V15, f"v15 改动了 v5 的既有段落：{b[:40]}…"


def test_history_versions_untouched_by_v15():
    """v15 不得往前污染：v1–v14 里不应出现这一节（历史快照不可改）。"""
    for v in ("v4", "v5", "v13", "v14"):
        assert "引用段集中化" not in build_system_prompt(v), v


def test_default_version_still_v5():
    """默认版本不许被 v15 顺手改掉。

    `if 'CIVIL_QA_PROMPT' not in os.environ` 这层保护是必要的：其它用例会通过
    `fc.activate_prompt()` 往 os.environ 写入版本，本用例不能据此断言默认值。
    """
    if "CIVIL_QA_PROMPT" not in os.environ:
        assert PROMPT_VERSION == "v5"
    assert build_system_prompt("v15") != build_system_prompt("v5")
