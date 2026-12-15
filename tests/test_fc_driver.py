"""Function Calling 通道的离线三路径测试。

本文件守四件事，全部离线（不触网、不花 API 预算）：

  1. tools 的 JSON Schema 与 `protocol.TOOLS` **同源**：改白名单一处，两个视图同步变；
  2. `CIVIL_QA_FC=1` 时 FC 为主通道，成功时直接返回结构化决策；
  3. FC 失败（未知工具名 / 端点报错 / 参数不可解析 / 无 tool_calls / 传输异常）
     自动降级回 JSON 路径，且**降级结果与纯 JSON 路径逐位一致**；
  4. 非法输出不崩，原始输出完整留在 `Decision.raw`（截断由 engine 的 raw_head 负责）。

为什么「逐位一致」要比整条 `Decision`
------------------------------------
只比 `tool` 与 `answer` 会漏掉 `raw`、`valid`、`error`、`args` 里的差异。降级路径的
价值正是「用户看不出走过哪条通道」，所以这里直接比 dataclass 全字段相等。
"""
from __future__ import annotations

import json
import os

import pytest

from app.loop import fc
from app.loop.driver import FakeDriver, Runtime
from app.loop.evidence import EvidencePool
from app.loop.protocol import (
    PROMPT_V4,
    PROMPT_V5,
    PROMPT_V6,
    PROMPT_VERSION,
    PROMPTS,
    TOOLS,
    build_system_prompt,
    parse_decision,
    tools_block,
    tools_schema,
)

QUESTION = '房东不退押金怎么办？'


def _runtime(question: str = QUESTION) -> Runtime:
    return Runtime(question=question, evidence=EvidencePool())


def _tool_call(name: str, args) -> dict:
    """构造一个最小可用的 chat.completions 响应（与真实端点同形）。"""
    raw = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    return {
        'choices': [
            {
                'message': {
                    'tool_calls': [
                        {
                            'id': 'call_1',
                            'type': 'function',
                            'function': {'name': name, 'arguments': raw},
                        }
                    ]
                }
            }
        ]
    }


def _json_baseline(question: str = QUESTION):
    """纯 JSON 路径的参照结果：同一剧本、全新实例，避免状态污染。"""
    return FakeDriver('normal').decide([], _runtime(question))


# ---------------- 1. 白名单同源 ----------------


def test_tools_schema_names_and_order_come_from_tools():
    names = [t['function']['name'] for t in tools_schema()]
    assert names == list(TOOLS)
    assert set(names) == set(TOOLS)


def test_tools_schema_params_match_tools_args():
    for entry in tools_schema():
        fn = entry['function']
        spec = TOOLS[fn['name']]
        params = fn['parameters']
        assert entry['type'] == 'function'
        assert params['type'] == 'object'
        # 参数名、顺序、必填集合都必须来自 TOOLS，不许 schema 里另写一份
        assert list(params['properties']) == list(spec['args'])
        # v7 起 `dimensions` 是可选参数：required 必须排除 OPTIONAL_ARGS，
        # 否则模型每条答案都被迫交维度（单一事实源仍是 protocol.TOOLS）。
        from app.loop.protocol import OPTIONAL_ARGS

        assert params['required'] == [a for a in spec['args'] if a not in OPTIONAL_ARGS]
        assert params['additionalProperties'] is False
        assert fn['description'] == spec['desc']


def test_adding_one_whitelist_entry_changes_both_views(monkeypatch):
    """同源性的强断言：只在 TOOLS 加一处，schema 与文本说明同时出现该工具。"""
    monkeypatch.setitem(TOOLS, 'check_article', {'desc': '按条号核对现行文本', 'args': {'query': '字符串，条号或法条名'}})
    names = [t['function']['name'] for t in tools_schema()]
    assert 'check_article' in names
    assert 'check_article' in tools_block()
    entry = next(t for t in tools_schema() if t['function']['name'] == 'check_article')
    assert entry['function']['description'] == TOOLS['check_article']['desc']
    assert list(entry['function']['parameters']['properties']) == list(TOOLS['check_article']['args'])


def test_array_argument_becomes_array_schema():
    entry = next(t for t in tools_schema() if t['function']['name'] == 'submit_plan')
    prop = entry['function']['parameters']['properties']['queries']
    assert prop['type'] == 'array'
    assert prop['items'] == {'type': 'string'}


# ---------------- 2. 开关与提示词 ----------------


def test_fc_disabled_returns_same_driver_object(monkeypatch):
    monkeypatch.delenv(fc.FC_ENV, raising=False)
    driver = FakeDriver('normal')
    assert fc.maybe_wrap(driver) is driver


def test_fc_enabled_wraps_inner_and_defaults_prompt_to_v8(monkeypatch):
    """FC 开启且用户未显式指定版本时，默认切到 v8。

    2026-11-15 之前这里钉的是 v6。v6 只是「在 v5 上加了一节通道说明」，正文**仍写着**
    「每次只输出一个 JSON 对象」，实测 `tool_choice=auto` 下模型服从该文本约束、把决策
    写成 JSON 字符串，38/38 次决策没有 tool_calls（`fc_ok=0`）。v8 把那一条替换成
    「必须用工具调用提交决策 + 保留 JSON 回退格式」，因此 FC 的默认提示词随之上移。

    这条守卫守的是「FC 默认版本 = 能让 tool_calls 出现的那个版本」，不是某个固定字符串；
    显式指定仍然优先（见下一条用例），诊断复现要能钉住 v5/v6。
    """
    monkeypatch.setenv(fc.FC_ENV, '1')
    # 用 setenv('') 而非 delenv：teardown 会把原值还原，即使 activate_prompt 后改过 os.environ
    monkeypatch.setenv('CIVIL_QA_PROMPT', '')
    inner = FakeDriver('normal')
    wrapped = fc.maybe_wrap(inner)
    assert isinstance(wrapped, fc.FCDriver)
    assert wrapped.inner is inner
    assert os.environ['CIVIL_QA_PROMPT'] == 'v9'
    assert fc.FC_PROMPT_VERSION == 'v9'


def test_explicit_prompt_version_is_not_overridden(monkeypatch):
    monkeypatch.setenv(fc.FC_ENV, '1')
    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    fc.maybe_wrap(FakeDriver('normal'))
    assert os.environ['CIVIL_QA_PROMPT'] == 'v5'


def test_default_prompt_version_untouched():
    """注册新版本不得改默认值：默认是 v5（跑批自证要显式指定版本）。

    原断言 'v4' 已过时：`protocol.py:249-256` 于 2026-11-24 依据 E1 实验证据把默认
    切到 v5（`CIVIL_QA_PROMPT=v4` 可逐位回退），契约守卫见
    `tests/test_prompt_contract.py::test_default_version_is_v5`。
    保留 `if 'CIVIL_QA_PROMPT' not in os.environ` 的顺序保护：本文件前面的用例会
    通过 fc.activate_prompt 写入 os.environ['CIVIL_QA_PROMPT']，不能据此断言默认值。
    """
    if 'CIVIL_QA_PROMPT' not in os.environ:
        assert PROMPT_VERSION == 'v5'


def test_v6_registered_and_renders_without_placeholder():
    assert 'v6' in PROMPTS
    rendered = build_system_prompt('v6')
    assert rendered.strip()
    assert '{{TOOLS}}' not in rendered
    assert 'submit_plan' in rendered
    assert '通道说明' in rendered


def test_v6_is_incremental_over_v5_and_leaves_history_alone():
    assert len(PROMPT_V6) > len(PROMPT_V5)
    for block in PROMPT_V5.split('\n\n'):
        b = block.strip()
        if len(b) < 12:
            continue
        assert b in PROMPT_V6, f'v6 改动了 v5 的既有段落：{b[:40]}…'
    assert '通道说明' not in PROMPT_V5
    assert '通道说明' not in PROMPT_V4


# ---------------- 3. 路径 A：FC 正常 ----------------


def test_fc_normal_path_returns_structured_decision(monkeypatch):
    monkeypatch.setenv(fc.FC_ENV, '1')
    seen: dict = {}

    def transport(messages, tools):
        seen['tools'] = [t['function']['name'] for t in tools]
        return _tool_call('submit_plan', {'queries': ['押金 返还', '租赁合同 解除']})

    inner = FakeDriver('normal')
    driver = fc.FCDriver(inner, transport=transport)
    dec = driver.decide([], _runtime())

    assert dec.valid is True
    assert dec.tool == 'submit_plan'
    assert dec.queries == ['押金 返还', '租赁合同 解除']
    assert seen['tools'] == list(TOOLS)
    assert driver.last_fallback_reason == ''
    assert inner.turn == 0  # FC 成功时不得触碰 JSON 路径的剧本状态


def test_fc_normal_path_answer_is_usable():
    def transport(messages, tools):
        return _tool_call('submit_answer', {'answer': '应当返还押金。<ref id="《民法典》#第733条"/>'})

    dec = fc.FCDriver(FakeDriver('normal'), transport=transport).decide([], _runtime())
    assert dec.valid is True
    assert dec.tool == 'submit_answer'
    assert '返还押金' in dec.answer


# ---------------- 4. 路径 B/C：FC 失败一律降级，且与纯 JSON 逐位一致 ----------------


@pytest.mark.parametrize(
    'bad',
    ['unknown_tool', 'no_tool_calls', 'endpoint_error', 'unparsable_args', 'transport_raises'],
)
def test_fc_failure_falls_back_bit_for_bit(bad, monkeypatch):
    """五种失败形态都降级，且结果与纯 JSON 路径**整条 Decision 相等**。"""
    monkeypatch.setenv(fc.FC_ENV, '1')
    baseline = _json_baseline()

    def transport(messages, tools):
        if bad == 'unknown_tool':
            return _tool_call('delete_everything', {'x': 1})
        if bad == 'no_tool_calls':
            return {'choices': [{'message': {'role': 'assistant', 'content': '{"tool": "submit_plan"}'}}]}
        if bad == 'endpoint_error':
            return {'error': {'message': 'model does not support tools'}}
        if bad == 'unparsable_args':
            return _tool_call('submit_plan', '{"queries": [')
        raise RuntimeError('connection reset by peer')

    driver = fc.FCDriver(FakeDriver('normal'), transport=transport)
    dec = driver.decide([], _runtime())

    assert dec == baseline
    assert driver.last_fallback_reason


def test_fc_endpoint_http_error_via_http_send_falls_back():
    """不注入 transport 时走 `_http_send`；没有 base_url 即视为端点不可用并降级。"""
    inner = FakeDriver('normal')  # FakeDriver 没有 base_url / _headers
    baseline = _json_baseline()
    driver = fc.FCDriver(inner)
    dec = driver.decide([], _runtime())
    assert dec == baseline
    assert 'base_url' in driver.last_fallback_reason


def test_fc_not_a_dict_response_falls_back():
    baseline = _json_baseline()
    driver = fc.FCDriver(FakeDriver('normal'), transport=lambda m, t: 'not json at all')
    assert driver.decide([], _runtime()) == baseline


# ---------------- 5. 参数容忍：多余丢、缺失降级、不崩 ----------------


def test_extra_arguments_are_dropped_not_fatal():
    data = _tool_call('search_knowledge', {'query': '押金 返还', 'top_k': 5, 'lang': 'zh'})
    dec = fc.decision_from_response(data)
    assert dec.valid is True
    assert dec.query == '押金 返还'
    assert 'top_k' not in dec.args and 'lang' not in dec.args


def test_arguments_as_json_string_are_accepted():
    data = _tool_call('search_knowledge', '{"query": "租赁 押金"}')
    dec = fc.decision_from_response(data)
    assert dec.valid is True
    assert dec.query == '租赁 押金'


def test_missing_arguments_fall_back_instead_of_crashing():
    baseline = _json_baseline()

    def transport(messages, tools):
        return {'choices': [{'message': {'tool_calls': [{'type': 'function', 'function': {'name': 'submit_plan'}}]}}]}

    driver = fc.FCDriver(FakeDriver('normal'), transport=transport)
    assert driver.decide([], _runtime()) == baseline


def test_unknown_tool_name_raises_fcfallback_with_raw_head():
    raw = json.dumps({'x': 'y' * 600}, ensure_ascii=False)
    data = {'choices': [{'message': {'tool_calls': [{'function': {'name': 'nope', 'arguments': raw}}]}}]}
    with pytest.raises(fc.FCFallback) as ei:
        fc.decision_from_response(data)
    assert 'nope' in str(ei.value)
    assert len(str(ei.value)) < 400  # 报错串里只带前 300 字符，不把整段塞进轨迹


# ---------------- 6. raw 完整性（engine 的 raw_head 依赖它） ----------------


def test_invalid_json_keeps_full_raw_for_engine_raw_head():
    text = '我认为应该先查合同法，再看民法典。' * 40
    dec = parse_decision(text)
    assert dec.valid is False
    assert dec.raw == text.strip()
    assert len(dec.raw) > 300  # protocol 不截断，截断是 engine 的职责
    assert fc.raw_head(dec.raw) == text.strip()[: fc.RAW_HEAD_LIMIT]
    assert len(fc.raw_head(dec.raw)) == 300


def test_fallback_decision_keeps_raw_from_json_path(monkeypatch):
    monkeypatch.setenv(fc.FC_ENV, '1')
    driver = fc.FCDriver(FakeDriver('protocol_error'), transport=lambda m, t: {'error': 'boom'})
    dec = driver.decide([], _runtime())
    assert dec.valid is False
    assert dec.raw  # raw 不能为空：engine 的 raw_head 只能从它取
    assert '合同法' in dec.raw


def test_raw_head_handles_none_and_short_text():
    assert fc.raw_head(None) == ''
    assert fc.raw_head('短') == '短'
    assert len(fc.raw_head('x' * 1000)) == 300
