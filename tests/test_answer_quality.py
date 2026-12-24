import pytest

from app.loop.protocol import PROMPT_V5, build_system_prompt, tools_block

ENV = 'CIVIL_QA_ANSWER_QUALITY'


@pytest.mark.parametrize('stage', [None, 'off', 'unknown', 'guard'])
def test_unchanged_prompt(stage, monkeypatch):
    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    monkeypatch.delenv(ENV, raising=False)
    if stage:
        monkeypatch.setenv(ENV, stage)
    assert build_system_prompt() == PROMPT_V5.replace('{{TOOLS}}', tools_block('v5'))


def test_single_variable_steps(monkeypatch):
    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    monkeypatch.setenv(ENV, 'off')
    baseline = build_system_prompt()
    historical = build_system_prompt('v17')
    monkeypatch.setenv(ENV, 'amount')
    amount = build_system_prompt()
    assert '具体数字留给用户补充' not in amount and '有效基数' in amount
    assert '逐页签名' not in amount and '58600' not in amount
    monkeypatch.setenv(ENV, 'facts')
    facts = build_system_prompt()
    assert '流程消息' in facts and '2-4 项' not in facts and '有效基数' in facts
    monkeypatch.setenv(ENV, 'all')
    all_parts = build_system_prompt()
    assert '受损对象' in all_parts and '流程消息' in all_parts and '有效基数' in all_parts
    assert build_system_prompt('v5') == baseline
    assert build_system_prompt('v17') == historical
    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v17')
    assert build_system_prompt() == historical


@pytest.mark.parametrize('stage', ['facts', 'all'])
def test_first_turn_fact_checks_and_rewrites(monkeypatch, stage):
    import re

    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    monkeypatch.setenv(ENV, 'amount')
    previous = build_system_prompt()
    assert '首轮命中 1-3 条' in previous
    monkeypatch.setenv(ENV, stage)
    prompt = build_system_prompt()
    strategy = prompt.split('## 二、检索策略')[1].split('## 三、')[0]
    analysis = prompt.split('## 三、法律分析方法')[1].split('## 四、')[0]
    answer = prompt.split('## 五、答案结构')[1].split('## 五之二')[0]
    assert '首轮命中 1-3 条' not in strategy
    assert '时间效力' in strategy and '先补查' in strategy
    assert '补查最多 2 次' in strategy and '新增 0 条，下一轮必须交卷' in strategy
    assert all(word in analysis for word in ('首答', '重写', '流程消息', '更正', '概括', '范围', '司法解释名称'))
    assert all(word in answer for word in ('首句', '已知', '未知', '更正', '形式', '整体效力'))
    assert '现有证据未覆盖相应条文' not in prompt
    assert '也要给出推导路径' not in prompt and '以下为学理推导' not in prompt
    assert '推导须逐步有据' in prompt and '拒答的唯一条件' in prompt
    assert re.findall(r'第\d+条', prompt) == re.findall(r'第\d+条', previous)
    assert prompt.split('## 可用工具')[1] == previous.split('## 可用工具')[1]


def test_parallel_questions_have_separate_authority_and_limits(monkeypatch):
    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    monkeypatch.setenv(ENV, 'facts')
    assert '受损对象' not in build_system_prompt()
    monkeypatch.setenv(ENV, 'all')
    prompt = build_system_prompt()
    strategy = prompt.split('## 二、检索策略')[1].split('## 三、')[0]
    answer = prompt.split('## 五、答案结构')[1].split('## 五之二')[0]
    assert '逐问' in strategy and '受损对象' in strategy and '例外' in strategy
    assert all(word in answer for word in ('主体', '受损对象', '原文', '减轻', '免除', '例外', '过错', '责任', '重写'))
    assert '共同例外' in answer and '条号区间' in answer
    assert '量词' in prompt and '待确认' in prompt


def test_only_all_expands_parallel_search_terms(monkeypatch):
    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    for stage in ('off', 'guard', 'amount', 'facts'):
        monkeypatch.setenv(ENV, stage)
        old = build_system_prompt()
        assert '只有补查时才需要换说法' in old and '只搜并列俗名' not in old
    monkeypatch.setenv(ENV, 'all')
    prompt = build_system_prompt()
    strategy = prompt.split('## 二、检索策略')[1].split('## 三、')[0]
    assert '只有补查时才需要换说法' not in strategy
    assert all(term in strategy for term in ('首轮', '制度名称', '分开查询', '主体', '行为', '对象', '情境', '后果', '只搜并列俗名'))
    assert '无专条' in prompt and '一般原则替代' in prompt and '逐项说明' in prompt
    assert prompt.split('## 可用工具')[1] == old.split('## 可用工具')[1]


def test_plan_expands_terms_per_query_without_changing_args(monkeypatch):
    from app.loop.protocol import Decision

    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    monkeypatch.setenv(ENV, 'all')
    raw = [' 好意同乘 无偿搭乘 ', '紧急救助', '自甘风险 文体活动', '紧急救助', ' ']
    plan = Decision('submit_plan', {'queries': raw.copy()})
    expected = ['好意同乘 无偿搭乘 非营运机动车', '紧急救助', '自甘风险 文体活动 自愿参加 其他参加者', '紧急救助']
    assert plan.queries == expected
    assert Decision('submit_plan', {'queries': expected}).queries == expected
    assert plan.args == {'queries': raw}
    assert Decision('submit_plan', {'queries': '免费搭车'}).queries == ['免费搭车 无偿搭乘 非营运机动车']
    assert Decision('submit_plan', {'queries': None}).queries == []


def test_followup_query_combines_concepts_once(monkeypatch):
    from app.loop.protocol import Decision

    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    monkeypatch.setenv(ENV, 'all')
    raw = ' 免费搭车与好意同乘 自甘风险的适用条件 '
    search = Decision('search', {'query': raw})
    expected = raw.strip() + ' 无偿搭乘 非营运机动车 自愿参加 文体活动 其他参加者'
    assert search.query == expected
    assert Decision('search', {'query': expected}).query == expected
    assert search.args == {'query': raw}
    assert Decision('search').query == ''
    assert Decision('search', {'query': '免费咨询 风险分担'}).query == '免费咨询 风险分担'


@pytest.mark.parametrize('version,stage', [('v5', s) for s in ('off', 'guard', 'amount', 'facts', 'unknown')] + [('v17', 'all')])
def test_query_terms_are_isolated(monkeypatch, version, stage):
    from app.loop.protocol import Decision

    monkeypatch.setenv('CIVIL_QA_PROMPT', version)
    monkeypatch.setenv(ENV, stage)
    assert Decision('submit_plan', {'queries': [' 好意同乘 ', '自甘风险']}).queries == ['好意同乘', '自甘风险']
    assert Decision('search', {'query': ' 免费搭车 '}).query == '免费搭车'


@pytest.mark.parametrize('raw,expected', [
    ('自甘、风险 文体 活动 其他-参加者', '自甘、风险 文体 活动 其他-参加者 自愿参加'),
    ('免费 搭车 无偿·搭乘 非营运-机动车', '免费 搭车 无偿·搭乘 非营运-机动车'),
    ('好意同乘 无偿 搭乘', '好意同乘 无偿 搭乘 非营运机动车'),
])
def test_query_term_matching_ignores_separators(monkeypatch, raw, expected):
    from app.loop.protocol import Decision

    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    monkeypatch.setenv(ENV, 'all')
    decision = Decision('search', {'query': raw})
    assert decision.query == expected
    assert decision.args == {'query': raw}
    assert Decision('search', {'query': expected}).query == expected
