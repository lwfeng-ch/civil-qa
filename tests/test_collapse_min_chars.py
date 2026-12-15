# -*- coding: utf-8 -*-
"""短塌缩下限的可配置覆盖：默认行为必须逐位不变。

背景（2026-11-24 实测）
----------------------
`collapse_rescue` 原本只在答案 ≥150 字时兜底（长塌缩）。逐题轨迹取证发现
T44/T48 两题的答案只有 **59–104 字**，连续 4 轮零引用、最终 `retry_exhausted`，
**兜底从未触发**——这就是「短塌缩没有任何兜底」的实证。

为此新增 `CIVIL_QA_COLLAPSE_MIN_CHARS` 环境变量允许下调下限。
但**不能改默认值**：既有测试锁定 `MIN_ANSWER_CHARS >= 150`，
且短答案插引用会主导答案内容（原始设计顾虑仍成立）。

所以本文件守两件事：
1. 不设环境变量时，`min_chars_from_env()` **必须**返回 150（默认逐位不变）；
2. 非法/过低的值必须被夹住，不能因为手滑把下限设成 0 导致到处插引用。
"""
from __future__ import annotations

from app.loop import collapse_rescue as cr


def test_default_unchanged_without_env(monkeypatch):
    """不设环境变量 → 必须等于 MIN_ANSWER_CHARS（150）。"""
    monkeypatch.delenv(cr.MIN_CHARS_ENV, raising=False)
    assert cr.min_chars_from_env() == cr.MIN_ANSWER_CHARS == 150


def test_env_override_lowers_threshold(monkeypatch):
    monkeypatch.setenv(cr.MIN_CHARS_ENV, "60")
    assert cr.min_chars_from_env() == 60


def test_env_override_can_raise(monkeypatch):
    monkeypatch.setenv(cr.MIN_CHARS_ENV, "300")
    assert cr.min_chars_from_env() == 300


def test_invalid_env_falls_back_to_default(monkeypatch):
    """非法值不得抛异常，必须退回默认。"""
    for bad in ("", "  ", "abc", "1e3", "六十"):
        monkeypatch.setenv(cr.MIN_CHARS_ENV, bad)
        assert cr.min_chars_from_env() == 150, bad


def test_too_small_value_is_clamped(monkeypatch):
    """低于 40 字的下限被夹到 40：更短的答案几乎无可挂靠句，插引用等于编造。"""
    for tiny in ("0", "-5", "1", "39"):
        monkeypatch.setenv(cr.MIN_CHARS_ENV, tiny)
        assert cr.min_chars_from_env() == 40, tiny


def test_env_is_read_via_mapping_too():
    """支持显式传 mapping（便于测试与离线脚本，不依赖进程环境）。"""
    assert cr.min_chars_from_env({cr.MIN_CHARS_ENV: "80"}) == 80
    assert cr.min_chars_from_env({}) == 150


def test_short_answer_actually_gets_refs():
    """机制验证：T44 那种 ~50 字短答案确实能插入引用（被阈值卡住的只是长度判断）。"""
    ans = "遗赠扶养协议的效力优先于法定继承。您照顾高奶奶多年，可以分给适当的遗产。"
    ev = [
        ("《民法典》#第1123条", "继承开始后，按照法定继承办理；有遗嘱的，按照遗嘱继承或者遗赠办理；有遗赠扶养协议的，按照协议办理"),
        ("《民法典》#第1131条", "对继承人以外的依靠被继承人扶养的人，或者继承人以外的对被继承人扶养较多的人，可以分给适当的遗产"),
    ]
    out, inserted = cr.insert_refs(ans, ev)
    assert inserted, "短答案也应能挂上相关条文引用"
    assert "<ref" in out
    # 论证正文不得被改写：剥掉新增的 ref 标签后应与原文一致
    import re
    stripped = re.sub(r'<ref\s+id="[^"]*"\s*/?>', "", out)
    assert stripped == ans
