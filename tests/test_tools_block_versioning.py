# -*- coding: utf-8 -*-
"""`tools_block` 必须按版本渲染：新增可选参数不得改变历史版本的最终提示词。

背景（2026-11-15 审计实证）
--------------------------
`{{TOOLS}}` 是**所有版本共用**的占位符，由 `tools_block()` 渲染。v7 给
`TOOLS["submit_answer"]["args"]` 加了可选参数 `dimensions`（用于论证维度清单），
于是同一个 `tools_block()` 的输出变了 —— 结果是 **v1–v6 的最终渲染全部 +74 字符**，
而这六个版本的正文一个字都没改。

实测证据（审计独立发现，两条互证）：
  - 同一份 `PROMPT_V5` 正文，B 跑（10:48，早于 v7）指纹 `6337726c` / 3947 字符，
    C 跑（13:54，晚于 v7）指纹 `ffc9eaae` / 4021 字符；
  - 跨 commit 渲染对比：v1 800→800（无占位符，幸免）、v2–v8 各 +74。

危害不是「多几个字符」，而是**历史跑批不可复现**：用今天的代码重跑 v4 对照，
得到的提示词已经不等于当时那份，而报告上的版本号还是 v4。这属于本项目反复归档的
「跑的是不是我以为的那份代码」失效。

修法：`tools_block(version)` 只在 `v7+` 渲染 `OPTIONAL_ARGS`。
必须守住的边界：
  1. v1–v6 渲染回到历史值（否则复现性没恢复）；
  2. **v9 渲染必须与修复前逐位相同**（否则今天四次 FC 实测全部作废）——
     这是本文件最重要的一条断言。
"""
from __future__ import annotations

import hashlib

import pytest

from app.loop import protocol as P


#: 2026-11-15 修复前的实测渲染字符数。v1–v6 是「历史值」，v7–v9 是「含 dimensions 的值」。
#: v9 = 4497 与 B3/B4/B5/B6 四跑的 summary.prompt_chars 一致。
EXPECTED_CHARS = {
    "v1": 800,
    "v2": 2012,
    "v3": 2876,
    "v4": 3509,
    "v5": 3947,
    "v6": 4268,
    "v7": 4284,
    "v8": 4536,
    "v9": 4497,
}

#: 历史跑批记录下来的指纹，用于证明「复现性真的恢复了」而不只是字符数对上。
HISTORICAL_FINGERPRINTS = {
    "v5": "6337726c",  # FC 冒烟 A/B 组（10:48 跑，早于 v7）
    "v9": "036aec10",  # FC 冒烟 B3/B4/B5/B6（本轮全部四次）
}


@pytest.mark.parametrize("version,chars", sorted(EXPECTED_CHARS.items()))
def test_render_chars_match_recorded_values(version: str, chars: int) -> None:
    got = len(P.build_system_prompt(version))
    assert got == chars, (
        f"{version} 渲染 {got} 字符，与记录值 {chars} 不符。"
        "v1–v6 变大说明新增可选参数又漏进了历史版本；"
        "v9 变化则会让本轮四次 FC 实测作废。"
    )


def test_v9_fingerprint_unchanged_after_fix() -> None:
    """最要紧的一条：修复不得改动 v9 —— 否则今天四跑全部失去可比性。"""
    sp = P.build_system_prompt("v9")
    fp = hashlib.sha256(sp.encode("utf-8")).hexdigest()[:8]
    assert fp == HISTORICAL_FINGERPRINTS["v9"], f"v9 指纹变成 {fp}，本轮实测将无法归因"


def test_v5_fingerprint_restored() -> None:
    """v5 必须回到历史指纹，证明「用今天的代码重跑历史对照」能复现。"""
    sp = P.build_system_prompt("v5")
    fp = hashlib.sha256(sp.encode("utf-8")).hexdigest()[:8]
    assert fp == HISTORICAL_FINGERPRINTS["v5"]


def test_dimensions_only_from_v7() -> None:
    """可选参数按版本过滤：v6 及以前不含 dimensions，v7 起才含。"""
    assert "dimensions" not in P.build_system_prompt("v1")
    assert "dimensions" not in P.build_system_prompt("v6")
    assert "dimensions" in P.build_system_prompt("v7")
    assert "dimensions" in P.build_system_prompt("v9")


def test_tools_schema_always_includes_dimensions() -> None:
    """FC 的 JSON Schema 视图与提示词文本视图不同：schema 永远含全量参数。

    两者不是同一件事：schema 交给端点做结构化约束，与提示词正文的版本无关。
    若这里也开始按版本过滤，FC 通道在 v7 之前就会缺字段。
    """
    schema = {s["function"]["name"]: s["function"]["parameters"] for s in P.tools_schema()}
    assert "dimensions" in schema["submit_answer"]["properties"]
    # 但 required 里不能有它（可选参数）
    assert "dimensions" not in schema["submit_answer"]["required"]


def test_whitelist_still_single_source() -> None:
    """按版本过滤参数不得绕过「白名单唯一来源」：工具名仍全部来自 TOOLS。"""
    for version in ("v6", "v9"):
        block = P.tools_block(version)
        for name in P.TOOLS:
            assert name in block
