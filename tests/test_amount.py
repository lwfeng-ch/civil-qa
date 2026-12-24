import pytest

from app.config import VerifyConfig
from app.verify.verdict import Verifier

QUESTION = '买机器总价12.5万，实际交了3万元定金，卖家违约，能要求双倍返还6万元吗？'
IDS = {'《民法典》#第586条', '《民法典》#第587条'}
CONDITION = '若已实交定金，收受方违约致合同目的不能实现，且超出部分按预付款退还。'
REFS = '《民法典》第586条、《民法典》第587条。'
GOOD = (CONDITION + '请求6万元不成立。上限：125,000元×20%=25000元；有效基数：25000元；'
        '双倍额：25000元×2=50000元；超出部分：30000元-25000元=5000元；合计：50000元+5000元=55000元。' + REFS)


@pytest.fixture
def verifier(monkeypatch, retriever):
    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    monkeypatch.setenv('CIVIL_QA_ANSWER_QUALITY', 'guard')
    return Verifier(retriever, VerifyConfig())


@pytest.fixture(scope='module')
def retriever(index_ready):
    from app.config import load_config
    from app.retrieval.hybrid import Retriever
    return Retriever(load_config())


def test_computed_values_survive_and_off_reverts(verifier, monkeypatch):
    result = verifier.verify(GOOD, IDS, True, QUESTION)
    assert result.passed and '55000元' in result.answer
    for switch in ('off', 'invalid'):
        monkeypatch.setenv('CIVIL_QA_ANSWER_QUALITY', switch)
        assert 'number_anchor_failed' in verifier.verify(GOOD, IDS, True, QUESTION).checks
    monkeypatch.setenv('CIVIL_QA_ANSWER_QUALITY', 'all')
    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v17')
    assert not verifier.verify(GOOD, IDS, True, QUESTION).passed


@pytest.mark.parametrize(('price', 'base', 'limit', 'double'), [
    ('15万', '3万', '30000元', '60000元'), ('200000元', '30000元', '40000元', '6万'),
])
def test_equal_and_under_cap(verifier, price, base, limit, double):
    q = QUESTION.replace('12.5万', price)
    answer = (f'{CONDITION}请求6万元成立。上限：{price}×20%={limit}；有效基数：{base}；'
              f'双倍额：{base}×2={double}；超出部分：0元；合计：{double}。{REFS}')
    assert verifier.verify(answer, IDS, True, q).passed


@pytest.mark.parametrize('draft', [
    REFS + '按规定返还。', GOOD.replace('55000元', '55000.01元'), GOOD + '另给6万元。',
    GOOD.replace('不成立', '成立'), GOOD.replace('25000元×2', '30000元×2'),
    GOOD.replace('有效基数：25000元', '有效基数：30000元'), GOOD.replace(CONDITION, ''),
    GOOD.replace('125,000', '12,5000'), GOOD.replace('20%', '30%'), GOOD + '合计六万元。',
    GOOD.replace('《民法典》第587条', ''), GOOD.replace('50000元+5000元', '5000元-50000元'),
])
def test_unsupported_amount_cannot_pass_even_with_question_exemption(verifier, draft, monkeypatch):
    monkeypatch.setenv('CIVIL_QA_NUMBER_QUESTION_EXEMPT', '1')
    result = verifier.verify(draft, IDS, True, QUESTION)
    assert result.status == 'retry' and result.feedback


@pytest.mark.parametrize('value', ['', '假设总价12.5万，', '总价12.5000001万，', '总价12.5万，另一个总价6万，'])
def test_missing_or_ambiguous_price(verifier, value):
    question = QUESTION.replace('总价12.5万，', value)
    assert not verifier.verify(GOOD, IDS, True, question).passed
    limited = '请确认合同总价，定金上限是主合同标的额的百分之二十，若收受方违约致合同目的不能实现，按有效定金双倍返还。' + REFS
    assert verifier.verify(limited, IDS, True, question).passed


def test_remaining_numbers_and_recheck(verifier):
    assert '999天' in verifier.verify(GOOD + '另需999天。', IDS, True, QUESTION).missing_numbers
    assert 'no_citation' in verifier.verify('只能要求部分返还。', IDS, True, QUESTION).checks
    assert not verifier.verify('只能要求部分返还。' + REFS, IDS, True, QUESTION).passed
    assert not verifier.verify(GOOD, {'《民法典》#第586条'}, True, QUESTION).passed
    assert verifier.verify('押金应按约处理。' + REFS, IDS, True, '押金怎么退？').passed


@pytest.mark.parametrize('wording', ['未实际交付', '并未支付', '准备支付', '不曾交付'])
def test_hypothetical_or_negated_payment(verifier, wording):
    assert not verifier.verify(GOOD, IDS, True, QUESTION.replace('实际交了', wording)).passed


def test_no_citation_precedes_numeric_repair(verifier):
    draft = '可以要求6万元。'
    first = verifier.verify(draft, IDS, True, QUESTION)
    assert 'no_citation' in first.checks and not first.passed
    assert 'number_anchor_failed' in first.checks
    repaired = verifier.verify(draft + REFS, IDS, True, QUESTION)
    assert not repaired.passed and 'amount_unverified' in repaired.checks
    assert verifier.verify(GOOD, IDS, True, QUESTION).passed


@pytest.mark.parametrize('replacement', ['收受方未违约', '付款方违约', '收受方不构成违约'])
def test_no_opposite_direction(verifier, replacement):
    assert not verifier.verify(GOOD.replace('收受方违约', replacement), IDS, True, QUESTION).passed


def test_missing_price_does_not_authorize_claim(verifier):
    question = QUESTION.replace('总价12.5万，', '')
    answer = '请补充总价。肯定可以按主张全额双倍返还。' + REFS
    assert not verifier.verify(answer, IDS, True, question).passed


def test_public_amounts(verifier):
    from scripts.run_answer_quality import questions
    a1, a2, a3 = questions()[:3]
    first = (CONDITION + '请求6万元不成立。上限：143000元×20%=28600元；有效基数：28600元；'
             '双倍额：28600元×2=57200元；超出部分：30000元-28600元=1400元；合计：57200元+1400元=58600元。' + REFS)
    second = (CONDITION + '请求6万元成立。上限：150000元×20%=30000元；有效基数：30000元；'
              '双倍额：30000元×2=60000元；超出部分：30000元-30000元=0元；合计：60000元+0元=60000元。' + REFS)
    assert verifier.verify(first, IDS, True, a1['question']).passed
    assert verifier.verify(second, IDS, True, a2['question']).passed
    assert not verifier.verify(second, IDS, True, a3['question']).passed
    assert not verifier.verify(second, IDS, True, a1['question']).passed


@pytest.mark.parametrize('factor', ['双倍', '二倍', '2 倍', '两倍'])
def test_spaced_amounts_still_require_calculation(verifier, factor):
    q = f'买机器总价 14.3 万，交了 3 万定金，收受方违约，能要求{factor}返还 6 万吗？'
    result = verifier.verify('应按有效定金计算。' + REFS, IDS, True, q)
    assert 'amount_unverified' in result.checks and '58600元' in result.feedback
    assert not verifier.verify('可按约返还。' + REFS, IDS, True, q).passed


@pytest.mark.parametrize('payment', [
    '交了3万元货款而非定金', '交了3万元货款不是定金', '商定交3万元定金但尚未支付',
    '实际交了3万元定金的说法不实', '商定交3万元定金，至今没有付款', '交定金3万元5角',
    '交定金3万元人民币整以外又补付一千元', '如果签约，交3万元定金', '交定金3万元至今未付',
])
def test_payment_must_be_an_actual_complete_deposit(verifier, payment):
    q = QUESTION.replace('实际交了3万元定金', payment)
    assert not verifier.verify(GOOD, IDS, True, q).passed


@pytest.mark.parametrize('change', [
    ('百分之二十', '百分之三十'), ('请确认合同总价', '请确认姓名'), ('收受方', '付款方'),
    ('按有效定金双倍返还', '按实交全额双倍返还'), ('若收受方', '收受方'),
    ('。', '。因此可以要求全额双倍返还。'), ('。', '。该请求应予支持。'),
    (REFS, '《民法典》第577条。'), (REFS, '《民法典》第586条。'),
])
def test_missing_price_needs_cited_conditional_rule(verifier, change):
    q = QUESTION.replace('总价12.5万，', '')
    limited = '请确认合同总价，定金上限是主合同标的额的百分之二十，若收受方违约致合同目的不能实现，按有效定金双倍返还。' + REFS
    assert not verifier.verify(limited.replace(*change), IDS | {'《民法典》#第577条'}, True, q).passed


@pytest.mark.parametrize('condition', [
    '若已实交定金，付款方违约致合同目的不能实现，收受方应将超出部分按预付款退还。',
    '若已实交定金，收受方违约。另因地震致合同目的不能实现，且超出部分按预付款退还。',
    CONDITION.replace('且超出部分', '超出部分当然应'), CONDITION.replace('且超出部分', '且超出部分不得'),
    CONDITION + '综上，买方可以要求全额双倍返还。', CONDITION + '结论：支持全部请求。',
    CONDITION + '请求成立。', CONDITION + '因此可以按全部实交额翻倍。',
    CONDITION + '给付方违约也适用双倍返还。', CONDITION + '结论：可以。',
])
def test_contradiction_cannot_hide_behind_valid_formula(verifier, condition):
    assert not verifier.verify(GOOD.replace(CONDITION, condition), IDS, True, QUESTION).passed


@pytest.mark.parametrize('summary', ['可获支持。', '可以退回全部定金的两倍。', '双倍返还请求可以成立。',
                                     '可以拿到全部双倍款。', '超额不退。', '实交定金均可翻倍。'])
def test_opposite_summary(verifier, summary):
    assert not verifier.verify(GOOD + summary, IDS, True, QUESTION).passed


def test_negative_comparison_and_missing_facts(verifier):
    assert verifier.verify('不能按全额双倍返还。' + GOOD, IDS, True, QUESTION).passed
    q = QUESTION.replace('总价12.5万，', '')
    answer = '缺少依据，定金上限是主合同标的额的百分之二十，若收受方违约致合同目的不能实现，按有效定金双倍返还。'
    assert not verifier.verify(answer + REFS, IDS, True, q).passed


@pytest.mark.parametrize('event,paid', [
    ('卖方未交货', True), ('卖方尚未交付货物', True), ('卖方没有交货', True), ('卖方尚未交付', True),
    ('买方未交定金', False), ('其实我没有交付定金', False), ('定金尚未支付', False), ('定金未交付', False),
])
def test_non_delivery_is_distinct_from_non_payment(verifier, event, paid):
    q = QUESTION.replace('卖家违约', event)
    result = verifier.verify((event + '。' if paid else '') + GOOD, IDS, True, q)
    assert result.passed is paid
    if paid:
        assert not verifier.verify(REFS + '按规则处理。', IDS, True, q).passed


@pytest.mark.parametrize('gap,valid', [
    ('请确认合同总价', True), ('合同总价尚未提供', True), ('不必核实姓名，请补充总价', True),
    ('无需确认合同总价', False), ('无须再核实总价', False), ('不用提供合同总价', False),
    ('不需要补充总价', False), ('合同总价未知，但无需确认合同总价', False),
])
def test_missing_price_requires_affirmative_gap(verifier, gap, valid):
    from scripts.run_answer_quality import questions
    q = questions()[2]['question']
    answer = gap + '，定金上限是主合同标的额的百分之二十，若收受方违约致合同目的不能实现，按有效定金双倍返还。' + REFS
    assert verifier.verify(answer, IDS, True, q).passed is valid


@pytest.mark.parametrize('price,claim,summary,valid', [
    ('15万', '6万', '不能按全额双倍返还。', False), ('15万', '6万', '能按全额双倍返还。', True),
    ('20万', '6万', '全部实交额不能翻倍。', False), ('20万', '6万', '可以按全部实交额翻倍。', True),
    ('20万', '7万', '可以按全部实交额翻倍，但不能全额支持该请求。', True),
    ('20万', '7万', '不能按全部实交额翻倍。', False), ('20万', '7万', '可以全额支持该请求。', False),
    ('20万', '6万', '不能全额支持该请求。', False), ('20万', '6万', '可以全额支持该请求。', True),
])
def test_summary_distinguishes_deposit_from_claim(verifier, price, claim, summary, valid):
    q = QUESTION.replace('12.5万', price).replace('6万', claim)
    limit = '3万' if price == '15万' else '4万'
    verdict = '不成立' if claim == '7万' else '成立'
    answer = (f'{summary}{CONDITION}请求{claim}元{verdict}。上限：{price}×20%={limit}；有效基数：3万；'
              f'双倍额：3万×2=6万；超出部分：0元；合计：6万。{REFS}')
    assert verifier.verify(answer, IDS, True, q).passed is valid


@pytest.mark.parametrize('correction,paid', [
    ('定金尚未支付给卖方', False), ('定金并没有实际交付给对方', False),
    ('我未向卖方支付定金', False), ('定金已支付给卖方', True),
    ('尾款尚未支付给卖方', True), ('卖方未交付货物', True),
])
def test_payment_correction_with_recipient(verifier, correction, paid):
    assert verifier.verify(GOOD, IDS, True, QUESTION + '更正：' + correction + '。').passed is paid


@pytest.mark.parametrize('prompt,valid', [
    ('无需您提供合同总价', False), ('无须贵方再确认合同总价', False), ('合同总价不需要你们另行核实', False),
    ('请您提供合同总价', True), ('您能提供合同总价吗？', True), ('无需您提供姓名，但请核实总价', True),
])
def test_gap_action_with_addressee(verifier, prompt, valid):
    q = QUESTION.replace('总价12.5万，', '')
    answer = prompt + '。定金上限是主合同标的额的百分之二十，若收受方违约致合同目的不能实现，按有效定金双倍返还。' + REFS
    assert verifier.verify(answer, IDS, True, q).passed is valid


@pytest.mark.parametrize('summary,allows_full', [
    ('合同目的不能实现则可按全额双倍返还。', True), ('合同目的不能实现则不能按全额双倍返还。', False),
    ('合同目的无法实现时全部实交额可以翻倍。', True), ('合同目的无法实现时全部实交额不得翻倍。', False),
    ('难道不能按全额双倍返还吗？', True), ('难道可以按全额双倍返还吗？', False),
    ('能否按全额双倍返还？', None),
])
def test_negation_binds_only_to_doubling(verifier, summary, allows_full):
    within = (CONDITION + '请求6万元成立。上限：15万×20%=3万；有效基数：3万；'
              '双倍额：3万×2=6万；超出部分：0元；合计：6万。' + REFS)
    assert verifier.verify(summary + GOOD, IDS, True, QUESTION).passed is (allows_full is not True)
    assert verifier.verify(summary + within, IDS, True, QUESTION.replace('12.5万', '15万')).passed is (allows_full is not False)
