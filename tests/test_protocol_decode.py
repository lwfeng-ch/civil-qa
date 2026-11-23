"""模型输出解码的鲁棒性测试。

为什么这批用例存在
------------------
2026-11-07 的 24 题端到端试跑里，65 次非法决策全部来自 JSON 解码失败：
  - `Expecting ',' delimiter`（36 次）：模型写长中文答案时，字符串内的换行与引号不转义
  - `Extra data`（21+ 次）：JSON 之后又跟了一段自然语言解释
另有两题（T55/T92）决策完全合法，但参数键名写成了中文 `answer_正文`，旧实现取到空串。

`parse_decision` 此前**没有任何测试覆盖**，所以这些缺陷长期未被发现。

修复必须同时满足两个方向，缺一不可：
  1. 畸形输入要能救回来（否则烧预算、降完成率）；
  2. **真畸形不能被当成成功**（否则系统会基于残缺内容作答，比失败更危险）。
第 2 条是本文件的 `test_unrecoverable_still_invalid` 守住的边界。
"""
from __future__ import annotations

import pytest

from app.loop.protocol import parse_decision, _insert_missing_commas, _balance_closers


def test_extra_data_with_trailing_prose():
    """JSON 之后跟自然语言解释 —— 实测 21+ 次，`Extra data`。"""
    text = '{"tool": "submit_answer", "args": {"answer": "第一句。"}}\n\n以上是回答，请参考。'
    d = parse_decision(text)
    assert d.valid is True
    assert d.tool == "submit_answer"
    assert d.answer == "第一句。"


def test_raw_newline_inside_json_string():
    """字符串内的裸换行 —— 实测 36 次，`Expecting ',' delimiter`。"""
    text = '{"tool": "submit_answer", "args": {"answer": "第一款：有效。\n第二款：返还。"}}'
    d = parse_decision(text)
    assert d.valid is True
    # 换行应作为字符串**内容**保留（两段文字都在同一答案里），而不是把字符串切断
    assert "第一款" in d.answer and "第二款" in d.answer
    assert "\n" in d.answer  # JSON 转义被还原成真实换行，这才是正确结果


def test_code_fence_with_trailing_explanation():
    text = '```json\n{"tool": "search_knowledge", "args": {"query": "押金 返还"}}\n```\n解释文字'
    d = parse_decision(text)
    assert d.valid is True
    assert d.tool == "search_knowledge"
    # search_knowledge 传单个 query（不是 queries 列表）
    assert d.query == "押金 返还"


def test_nested_object_with_trailing_prose():
    text = '{"tool": "submit_plan", "args": {"queries": ["押金 返还", "租赁 终止"]}} 综上，接着检索。'
    d = parse_decision(text)
    assert d.valid is True
    assert d.queries == ["押金 返还", "租赁 终止"]


@pytest.mark.parametrize("key", ["answer_正文", "answer"])
def test_chinese_argument_key_fallback(key):
    """中文键名回退：T55/T92 因 `answer_正文` 取到空串而 give_up。"""
    text = '{"tool": "submit_answer", "args": {"%s": "应返还押金。"}}' % key
    d = parse_decision(text)
    assert d.valid is True
    assert d.answer == "应返还押金。"


def test_chinese_citation_key_fallback():
    text = (
        '{"tool": "submit_answer", "args": {"answer_正文": "应返还押金。",'
        ' "引用": ["《民法典》#第733条"]}}'
    )
    d = parse_decision(text)
    assert d.valid is True
    assert d.citation_args == ["《民法典》#第733条"]


def test_valid_baseline_unchanged():
    """合法输入的解析结果不能被修复逻辑改变。"""
    text = '{"tool": "submit_answer", "args": {"answer": "应返还押金。"}}'
    d = parse_decision(text)
    assert d.valid is True
    assert d.answer == "应返还押金。"


def test_unrecoverable_still_invalid():
    """边界：真畸形不能被当成功。

    修复只做「截断 JSON 之外的尾巴」与「转义引号内裸字符」两件事，
    一个不闭合的对象无法通过深度匹配，必须保持 invalid。
    """
    d = parse_decision('{"tool": "submit_answer", "args": {"answer": "没有闭合')
    assert d.valid is False
    assert d.error


# ---------------- 缺尾括号（eval-runner 猴补 httpx 抓到的真实形态） ----------------
#
# 实测证据（2026-11-07）：模型会稳定漏写最外层 `}` —— 子对象 `args` 的 `}` 写完，
# 包住整个对象的 `}` 忘了。三次采样输出长度同为 122，`finish_reason=stop`
# （不是被 max_tokens 截断），属确定性行为。补 1 个 `}` 即可解析成功。
# 这一类曾导致 v2 里 8 道题被判 `idle_loop`（cit=0、4 轮、约 6k token）。

MISSING_ONE_BRACE = (
    '{"tool": "submit_plan", "args": {"queries": ["租赁合同解除条件", "违约责任",'
    ' "定金罚则", "合同效力要求"]}'
)


def test_missing_one_closing_brace_recovered():
    d = parse_decision(MISSING_ONE_BRACE)
    assert d.valid is True
    assert d.tool == "submit_plan"
    assert len(d.queries) == 4


def test_missing_two_braces_recovered():
    d = parse_decision('{"tool": "submit_answer", "args": {"answer": "ok"')
    assert d.valid is True
    assert d.tool == "submit_answer"


def test_too_many_missing_braces_still_invalid():
    """缺口 >2 说明是真畸形：补齐等于凭空构造内容，必须保持 invalid。"""
    d = parse_decision('{"tool": "submit_answer", "args": {"x": {"y": {')
    assert d.valid is False


def test_missing_brace_plus_raw_newline():
    """复合畸形：缺尾括号 + 字符串内裸换行，两者都要被补救。"""
    d = parse_decision('{"tool": "submit_answer", "args": {"answer": "第一行\n第二行"}')
    assert d.valid is True
    assert "第一行" in d.answer


def test_brace_fix_does_not_alter_valid_input():
    """补齐逻辑不能改变合法输入的解析结果。"""
    text = '{"tool": "submit_answer", "args": {"answer": "ok"}}'
    d = parse_decision(text)
    assert d.valid is True
    assert d.answer == "ok"
    # 花括号出现在字符串内部时不应被误计为结构缺口
    d2 = parse_decision('{"tool": "submit_answer", "args": {"answer": "公式 {a}"}}')
    assert d2.valid is True
    assert "{a}" in d2.answer



def test_empty_response_invalid():
    assert parse_decision("").valid is False


# ---------------- 未知工具名 / 多余参数 / 缺失参数（2026-11-14，FC 驱动线扩充） ----------------
#
# Function Calling 通道把「工具名 + 参数」交给端点做结构约束，但模型仍可能给出
# 白名单外的名字、Schema 外的多余参数、或者干脆不给参数。三种形态都不得抛异常：
# 前两种要能被判定为非法 / 被无害丢弃，缺失参数要能被上层看到并处理。


def test_unknown_tool_name_invalid_but_raw_kept():
    """未知工具名：不崩、判非法、原始输出完整留在 raw（engine 取前 300 字符）。"""
    text = '{"tool": "delete_all_data", "args": {"x": 1}}'
    d = parse_decision(text)
    assert d.valid is False
    assert d.tool == 'delete_all_data'
    assert d.error
    assert d.raw == text


def test_extra_arguments_do_not_break_known_tool():
    """Schema 之外的多余参数：解析不失败，取值只看白名单里定义的键。"""
    d = parse_decision('{"tool": "search_knowledge", "args": {"query": "押金 返还", "top_k": 5}}')
    assert d.valid is True
    assert d.query == '押金 返还'


def test_missing_arguments_do_not_raise():
    """只给工具名、不给 args：不得 KeyError，交上层按空参数处理。"""
    d = parse_decision('{"tool": "submit_answer"}')
    assert d.valid is True
    assert d.answer == ''


def test_long_invalid_output_keeps_full_raw_for_engine_truncation():
    """raw 完整保留；截断是 engine 的事，protocol 不提前砍。"""
    text = '我认为应先查合同法。' * 60
    d = parse_decision(text)
    assert d.valid is False
    assert d.raw == text
    assert len(d.raw) > 300


# ---------------- 结构层缺逗号补救（P0-1，2026-11-22 启用） ----------------


class TestInsertMissingCommas:
    """结构层缺逗号补救（P0-1）。

    取证：2688 全量基线 41/269 次非法全部是 `Expecting ',' delimiter`
    （reports/eval-2688全量基线-2026-11-15.md §4.2）；
    FC归因 §3 已用离线构造排除截断/多闭合/缺尾括号。
    """

    def test_member_after_string_value(self):
        # 复现形态：字符串值结束后换行直接跟下一成员，缺逗号
        raw = '{"tool": "submit_answer"\n"args": {"answer": "结论。"}}'
        d = parse_decision(raw)
        assert d.valid is True
        assert d.tool == "submit_answer"
        assert d.answer == "结论。"

    def test_member_after_brace(self):
        raw = '{"tool": "submit_plan", "args": {"queries": ["一"]}\n"note": "x"}'
        d = parse_decision(raw)
        assert d.valid is True
        assert d.queries == ["一"]

    def test_element_after_string_in_array(self):
        raw = '{"tool": "submit_plan", "args": {"queries": ["一" "二"]}}'
        d = parse_decision(raw)
        assert d.valid is True
        assert d.queries == ["一", "二"]

    def test_string_internal_not_touched(self):
        # 字符串内部的裸换行由转义层负责，补逗号层不得在字符串内部插字符
        raw = '{"tool": "submit_answer", "args": {"answer": "第一行 第二行 合同有效成立"}}'
        d = parse_decision(raw)
        assert d.valid is True
        assert d.answer == "第一行 第二行 合同有效成立"
        assert "," not in d.answer

    def test_legal_json_bitwise_unchanged(self):
        raw = '{"tool": "submit_plan", "args": {"queries": ["一", "二"]}}'
        assert _insert_missing_commas(raw) == raw

    def test_closing_sequence_no_comma(self):
        raw = '{"tool": "submit_plan", "args": {"queries": ["一"]}}'
        assert _insert_missing_commas(raw) == raw

    def test_nested_legal_unchanged(self):
        raw = '{"a": {"b": [1, 2]}, "c": "d"}'
        assert _insert_missing_commas(raw) == raw


class TestBalanceClosers:
    """栈式闭合符补齐（2026-11-23 取证：`Expecting ',' delimiter` 的真实形态）。

    取证：E0 跑批 29/262 次非法决策全部是「漏写数组 `]`」——
    `{"tool": "submit_plan", "args": {"queries": ["a", "b", "c", "d"}}`
    （`[` 1 个、`]` 0 个）。解析器在数组上下文期望「`,` 或 `]`」，
    遇到 `}` 报 `Expecting ',' delimiter`——报错文案只提逗号，导致 11-15 归因被误导。
    """

    REAL_FAILED = (
        '{"tool": "submit_plan", "args": {"queries": ['
        '"羽毛球杀球致人视力受损的民事责任基础", '
        '"侵权责任构成要件中过错的认定标准", '
        '"体育活动中意外伤害的免责事由与例外情形", '
        '"人身损害赔偿的范围与计算依据"}}'
    )

    def test_real_failed_sample_parses(self):
        # 真实失败样本：漏 `]`，必须救回且四条查询完整
        d = parse_decision(self.REAL_FAILED)
        assert d.valid is True
        assert d.tool == "submit_plan"
        assert len(d.queries) == 4
        assert d.queries[0].startswith("羽毛球杀球")

    def test_balance_adds_missing_bracket(self):
        fixed = _balance_closers(self.REAL_FAILED)
        assert fixed.count("[") == fixed.count("]") == 1
        assert fixed.endswith('"]}}')

    def test_legal_json_identity(self):
        raw = '{"a": {"b": [1, 2]}, "c": "d"}'
        assert _balance_closers(raw) == raw

    def test_string_internal_brackets_untouched(self):
        raw = '{"tool": "submit_answer", "args": {"answer": "[括号内] 不该动", "x": 1}}'
        assert _balance_closers(raw) == raw

    def test_trailing_extra_bracket_dropped(self):
        raw = '{"tool": "submit_plan", "args": {"queries": ["一"]}}\n]'
        d = parse_decision(raw)
        assert d.valid is True
        assert d.queries == ["一"]

    def test_missing_tail_brace_filled(self):
        # 尾部缺 `}` 由 `_close_unbalanced_braces` 负责（净缺口 ≤2 可补），
        # 本函数只处理「闭合符与栈顶不匹配」的漏 `]` 形态。
        raw = '{"tool": "submit_plan", "args": {"queries": ["一"]}'
        d = parse_decision(raw)
        assert d.valid is True
        assert d.queries == ["一"]
