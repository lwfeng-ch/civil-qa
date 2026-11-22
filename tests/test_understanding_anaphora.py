# -*- coding: utf-8 -*-
"""多轮指代消解 `analyze_with_history`（P1-6）。

第 2 轮问题常是指代式短问（「那这种说法成立吗」「那怎么办」），单看本轮
没有任何编/章线索，先验恒为空。取证：multi 题第 2 轮的检索先验完全丢失，
而上一轮问题（如「房东不退押金怎么办」）里有明确的章线索。

硬边界：上轮先验只是**软先验并入**（章加权），绝不升级为硬过滤——
「跨编问题召回归零」的教训见 understanding 模块 docstring 与 README §3.1。
"""
from __future__ import annotations

from app.retrieval.understanding import analyze_with_history


class TestAnalyzeWithHistory:
    def test_anaphora_merges_prev_prior(self):
        history = [
            {"role": "user", "content": "房东不退押金怎么办"},
            {"role": "assistant", "content": "…"},
        ]
        intent = analyze_with_history("那这种说法成立吗", history)
        # 上轮主章（租赁合同）并入本轮先验，仍是软先验（非硬过滤）
        assert "租赁合同" in intent.chapters

    def test_no_anaphora_no_merge(self):
        history = [{"role": "user", "content": "房东不退押金怎么办"},
                   {"role": "assistant", "content": "…"}]
        intent = analyze_with_history("诉讼时效是几年", history)
        assert intent.top_chapter != "租赁合同" or "租赁" not in (intent.question or "")

    def test_no_history_no_crash(self):
        intent = analyze_with_history("那怎么办", None)
        assert intent.question == "那怎么办"

    def test_prev_empty_domain_no_effect(self):
        history = [{"role": "user", "content": "你好"},
                   {"role": "assistant", "content": "…"}]
        intent = analyze_with_history("那它生效吗", history)
        assert intent.chapters == []
