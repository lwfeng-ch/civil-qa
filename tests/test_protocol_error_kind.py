# -*- coding: utf-8 -*-
"""非法决策的**归因分类**与三类输入的防御性处理（2026-12-15）。

为什么要有这个文件
------------------
线上只显示了一个错误串：`JSON 解析失败: Expecting value: line 1 column 1 (char 0)`。
它同时覆盖了三种性质完全不同的输入：

  1. **空内容**        —— 上游什么都没给（或只给了零宽字符）
  2. **非 JSON 内容**  —— 模型直接写了一篇答案正文，压根没走工具协议
  3. **上游输出异常**  —— 正文不是字符串 / 被截断 / 端点故障

旧实现的处置是：全部报同一个串、给同一句「你的 JSON 语法有错」的纠偏提示。
对第 2 类来说那是**错误诊断**——模型会去「修语法」而不是「改用具协议」，
实测 `3607d6971bc7` 就是这样连坏两次、被 `protocol_failure` 判死的。

本文件钉住四件事：
  - 三类输入各自的 `error_kind` 与文案（可聚合、可读）；
  - 不同 kind 的纠偏提示**不再串味**（`non_json` 不许出现「语法」字样）；
  - 两个新开关默认关，关闭时行为与改动前一致；
  - 合法但顶层非对象不再被说成「解析失败」（原实现是**死代码**：
    `顶层不是 JSON 对象` 那句写在 `return` 之后，永远执行不到）。
"""
from __future__ import annotations

import json

import pytest

from app.loop.protocol import (
    ANSWER_PASSTHROUGH_ENV,
    ARRAY_GUARD_ENV,
    parse_decision,
    protocol_error_message,
)

#: 改动前 `protocol_error_message` 的逐字文案（kind="" 时必须完全一致）。
#:
#: 不用 `str.format`：示例行里本身带 `{` `}`，`format` 会把它当占位符
#: （实测 `KeyError: '"tool"'`）。这里只做一次字面替换，语义更直白。
_LEGACY_TEMPLATE = (
    "［协议纠偏］你的上次输出无法解析：<ERR>。\n"
    "请只输出一个 JSON 对象，形如：\n"
    '{"tool": "submit_plan", "args": {"queries": ["查询1", "查询2"]}}\n'
    "可用工具仅有 submit_plan、search_knowledge、submit_answer。"
)


def _legacy_message(err: str) -> str:
    return _LEGACY_TEMPLATE.replace("<ERR>", err)
_LEGACY_MESSAGE = (
    "［协议纠偏］你的上次输出无法解析：{err}。\n"
    "请只输出一个 JSON 对象，形如：\n"
    '{"tool": "submit_plan", "args": {"queries": ["查询1", "查询2"]}}\n'
    "可用工具仅有 submit_plan、search_knowledge、submit_answer。"
)

_NATURAL_LANGUAGE = (
    "## 结论\n"
    "只有口头约定、没有书面合同、没有常规证据，并不等于无法维权。"
    "法院认定租赁关系与押金事实，会综合考量履行行为与电子数据，"
    "只要能形成高度盖然性的证据链，即可支持返还押金请求。"
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """两个开关都必须从「未设置」起步，否则开关守卫测不出来。"""
    monkeypatch.delenv(ANSWER_PASSTHROUGH_ENV, raising=False)
    monkeypatch.delenv(ARRAY_GUARD_ENV, raising=False)


# ---------------------------------------------------------------- 1. 空内容


@pytest.mark.parametrize("text", ["", "   ", "\n\n\t ", "\u200b", "\ufeff", "\u200b\ufeff  "])
def test_empty_content_is_kind_empty(text):
    """空内容（含只有不可见字符）→ kind=empty，且**不得**被直通包装成答案。"""
    d = parse_decision(text)
    assert d.valid is False
    assert d.error_kind == "empty"
    assert d.error == "空响应"


# ------------------------------------------------------------ 2. 非 JSON 内容


def test_non_json_is_not_reported_as_syntax_error():
    """非 JSON 正文必须报成因，而不是把 JSON 解析器的报错当原因。

    旧实现：`JSON 解析失败: Expecting value: line 1 column 1 (char 0)` ——
    「第 1 列缺值」只说明第一个字符不是 JSON 值，不说明模型「语法写坏了」，
    按它去纠偏会把模型引向错误方向。
    """
    d = parse_decision(_NATURAL_LANGUAGE)
    assert d.valid is False
    assert d.error_kind == "non_json"
    assert "Expecting value" not in d.error
    assert d.raw == _NATURAL_LANGUAGE  # 原文必须完整保留给引擎写 raw_head


def test_bad_syntax_still_keeps_the_real_parser_error():
    """有 `{` 且结构真坏掉时，仍要把真实解析错误报出来（不能一刀切掉诊断信息）。"""
    d = parse_decision('{"tool": "submit_plan", "args": {"queries": ["a",}}')
    assert d.valid is False
    assert d.error_kind == "bad_syntax"
    assert "Expecting value" in d.error


def test_legal_json_with_non_object_top_level_is_bad_shape():
    """合法 JSON 但顶层非对象 → 说「顶层不对」，不再说「解析失败 / 未知错误」。

    旧实现这两句是**互斥的死分支**：`顶层不是 JSON 对象` 写在 `return` 之后，
    于是 `[1,2,3]` / `"hello"` / `42` / `null` 全被错报成
    `JSON 解析失败: 未知错误`——把「形状不对」说成「解析不了」。
    """
    for text, type_name in (
        ("[1,2,3]", "list"),
        ('"hello"', "str"),
        ("42", "int"),
        ("null", "NoneType"),
    ):
        d = parse_decision(text)
        assert d.valid is False, text
        assert d.error_kind == "bad_shape", text
        assert type_name in d.error, text
        assert "解析失败" not in d.error, text


# --------------------------------------------------------- 3. 上游输出异常


def test_upstream_content_shape_is_normalized():
    """上游把正文给成 `[{"type":"text","text":...}]` 时必须能取到文本。

    旧实现直接 `content.strip()` 抛 AttributeError，被 `except Exception` 吞成
    `模型调用失败: AttributeError…` 并标 `transport_error=True` —— 归因落到
    「传输层故障」，而模型其实完整答对了。driver 层的响应构造见
    `tests/test_driver_content_shape.py`。
    """
    payload = '{"tool": "submit_plan", "args": {"queries": ["押金 返还"]}}'
    d = parse_decision(payload)
    assert d.valid is True
    assert d.queries == ["押金 返还"]


def test_valid_decision_kind_defaults_to_empty_string():
    """合法决策的 `error_kind` 必须是空串（消费方据此判断「有没有归因」）。"""
    d = parse_decision('{"tool": "submit_plan", "args": {"queries": ["a"]}}')
    assert d.valid is True
    assert d.error_kind == ""
    assert d.passthrough is False


# ------------------------------------------------------- 4. 纠偏文案按 kind 分叉


def test_protocol_message_without_kind_is_bit_identical():
    """外部调用方只传 error 时，文案必须与改动前逐字一致（兼容硬约束）。"""
    assert protocol_error_message("空响应") == _legacy_message("空响应")


def test_non_json_hint_does_not_talk_about_json_syntax():
    """`non_json` 的纠偏不许提「JSON 语法」——那不是它的病因。"""
    msg = protocol_error_message("非 JSON 输出（未检测到 JSON 对象）", "non_json")
    assert "语法" not in msg
    assert "submit_answer" in msg
    assert "answer" in msg


def test_bad_syntax_hint_does_talk_about_structure():
    msg = protocol_error_message("JSON 解析失败: x", "bad_syntax")
    assert "转义" in msg or "缺少" in msg


def test_upstream_hint_does_not_promise_exemption():
    """上游异常不得出现「不记作你的协议错误」这类免责承诺。

    它会教出「多失败几次可免责」的行为，等于把预算控制权交给模型
    （架构评审 2026-12-15 红线）。
    """
    msg = protocol_error_message("上游正文不是字符串", "upstream")
    assert "不记作" not in msg and "免责" not in msg
    assert msg == _legacy_message("上游正文不是字符串")


# --------------------------------------------------------------- 5. 开关守卫


def test_answer_passthrough_off_by_default():
    """默认关：自然语言正文仍然是非法决策（与改动前逐位一致）。"""
    d = parse_decision(_NATURAL_LANGUAGE, turn=3)
    assert d.valid is False
    assert d.error_kind == "non_json"


def test_answer_passthrough_on_wraps_long_chinese(monkeypatch):
    monkeypatch.setenv(ANSWER_PASSTHROUGH_ENV, "1")
    d = parse_decision(_NATURAL_LANGUAGE, turn=3)
    assert d.valid is True
    assert d.tool == "submit_answer"
    assert d.answer == _NATURAL_LANGUAGE
    # 必须留痕：否则轨迹里「模型按协议交卷」与「系统包装」不可区分
    assert d.passthrough is True


def test_answer_passthrough_never_applies_on_first_turn(monkeypatch):
    """首轮必须交检索计划：此时直通只会被 engine 判回，白烧一轮。"""
    monkeypatch.setenv(ANSWER_PASSTHROUGH_ENV, "1")
    for turn in (0, 1):
        d = parse_decision(_NATURAL_LANGUAGE, turn=turn)
        assert d.valid is False, turn
        assert d.error_kind == "non_json", turn


def test_answer_passthrough_rejects_degenerate_inputs(monkeypatch):
    """直通判据必须保守：空内容 / 含 `{` / 过短 / 无中文 一律不包装。"""
    monkeypatch.setenv(ANSWER_PASSTHROUGH_ENV, "1")
    cases = [
        "",                          # 空
        "   ",                       # 只有空白
        "\u200b\ufeff",              # 只有不可见字符
        "好的",                      # 太短
        '{"answer": "没有闭合',      # 含 `{`：这是 bad_syntax，必须走补救
        "This is an English paragraph that is long enough but has no Chinese at all.",
    ]
    for text in cases:
        d = parse_decision(text, turn=3)
        assert d.valid is False, repr(text)
        assert d.passthrough is False, repr(text)


def test_array_guard_off_by_default_keeps_legacy_behaviour():
    """默认关：顶层数组仍按旧行为从里面挖第一个对象（关闭时逐位不变）。"""
    text = (
        '[{"tool":"submit_plan","args":{"queries":["a"]}},'
        '{"tool":"submit_answer","args":{"answer":"B"}}]'
    )
    d = parse_decision(text)
    assert d.valid is True
    assert d.tool == "submit_plan"


def test_array_guard_on_rejects_multi_decision_array(monkeypatch):
    """打开守卫：一次给两条决策的数组必须判非法，不能静默只取第一条。

    这是本层唯一「非法输出静默变合法」的路径（架构评审 2026-12-15）：
    第二个对象被丢弃，而系统以为模型按协议交卷了。
    """
    monkeypatch.setenv(ARRAY_GUARD_ENV, "1")
    text = (
        '[{"tool":"submit_plan","args":{"queries":["a"]}},'
        '{"tool":"submit_answer","args":{"answer":"B"}}]'
    )
    d = parse_decision(text)
    assert d.valid is False
    assert d.error_kind == "bad_shape"
    assert "数组" in d.error


def test_array_guard_does_not_block_normal_outputs(monkeypatch):
    """守卫只拦「整段是数组」，正文里顺带出现 `[` 的畸形仍交给补救链。"""
    monkeypatch.setenv(ARRAY_GUARD_ENV, "1")
    d = parse_decision('说明[1] {"tool":"submit_plan","args":{"queries":["a"]}}')
    assert d.valid is True
    assert d.tool == "submit_plan"
    # 代码围栏里的数组同样要拦（围栏只剥壳，不改变「整段是数组」这一事实）
    d = parse_decision('```json\n[{"tool":"submit_plan"}]\n```')
    assert d.valid is False


def test_legacy_repairs_still_work_with_both_switches_on(monkeypatch):
    """两个开关打开时，既有五层补救（围栏/截断/转义/补括号/补逗号）不得退化。"""
    monkeypatch.setenv(ANSWER_PASSTHROUGH_ENV, "1")
    monkeypatch.setenv(ARRAY_GUARD_ENV, "1")
    cases = [
        '{"tool": "submit_plan", "args": {"queries": ["a"]}} 综上，接着检索。',
        '```json\n{"tool": "submit_plan", "args": {"queries": ["a"]}}\n```',
        '{"tool": "submit_plan", "args": {"queries": ["a"',
        '{"tool": "submit_plan", "args": {"queries": ["a", "b", "c", "d"}}',
    ]
    for text in cases:
        d = parse_decision(text)
        assert d.valid is True, text
        assert d.tool == "submit_plan", text


def test_error_kind_is_json_serializable():
    """`error_kind` 要能直接进轨迹（trace 每行是一次 json.dumps）。"""
    d = parse_decision("[1,2,3]")
    assert json.dumps({"error_kind": d.error_kind, "error": d.error}, ensure_ascii=False)
