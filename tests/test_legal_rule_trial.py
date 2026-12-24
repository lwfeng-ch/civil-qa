"""四条候选规则的公开开发测试，仅使用构造事实和本机公开法源。"""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.corpus.parser import Article
from app.verify.legal_rules import Branch, Fact, matches_source, validate_catalog


@pytest.fixture(scope="module")
def sources(index_ready):
    path = Path(__file__).resolve().parents[1] / "data/index/articles.jsonl"
    with path.open(encoding="utf-8") as stream:
        return {row["article_no"]: Article.from_dict(row) for row in map(json.loads, stream)
                if row["article_no"] in (679, 680, 734, 1124) and row["law_abbr"] == "民法典"}


def test_trial_declarations_match_complete_sources(sources):
    from app.verify.legal_rule_trial import TRIAL_RULES

    validate_catalog(TRIAL_RULES)
    assert tuple(rule.article_no for rule in TRIAL_RULES) == (679, 680, 734, 1124)
    assert all(rule.branches and matches_source(rule, sources[rule.article_no]) for rule in TRIAL_RULES)


def decisions(number, *turns):
    from app.verify.legal_rule_trial import TRIAL_RULES, decide

    return decide(next(rule for rule in TRIAL_RULES if rule.article_no == number), turns)


def test_another_declaration_needs_no_executor_changes():
    from app.verify.legal_rule_trial import TRIAL_RULES, decide

    rule = replace(TRIAL_RULES[0], id="example", article_no=1,
                   facts=(Fact("通知", "已通知", "未通知"), Fact("撤回", "已撤回", "未撤回")),
                   branches=(Branch("通知生效", ("通知",), ("撤回",), "通知生效", "通知未生效"),))
    validate_catalog((rule,))
    assert decide(rule, ("已通知。",))[0].missing == ("撤回",)
    assert decide(rule, ("已通知且未撤回。",))[0].state == "支持"
    assert decide(rule, ("已通知，已撤回。",))[0].state == "排除"
    assert decide(rule, ("已通知。", "未通知。"))[0].state == "冲突"


NATURAL = "借贷双方均为自然人。"
DELIVERED = "出借人已实际交付借款。"
RENT = "租期已满，我继续居住，房东没有异议。"
GIFT = "我是受遗赠人，从知道受遗赠之日起已过60天，我一直没有表态。"
HEIR = "继承开始后，我是继承人，一直没有表示放弃继承。"


@pytest.mark.parametrize(("turns", "state"), [
    ((NATURAL + DELIVERED,), "支持"),
    ((NATURAL + "只有借条，尚未收到借款。",), "排除"),
    (("贷款人是一家公司。" + DELIVERED,), "排除"),
    ((NATURAL + "我签了借条。",), "未知"),
    ((NATURAL + "贷款人是否已经交付借款？",), "未知"),
    ((NATURAL + "如果出借人已实际交付借款，会怎样？",), "未知"),
    ((NATURAL + "对方说‘出借人已实际交付借款’。",), "未知"),
    ((NATURAL + "借款人已向出借人转账还款。",), "未知"),
    ((NATURAL + DELIVERED, "出借人没有交付借款。"), "冲突"),
    ((NATURAL + DELIVERED, "更正，出借人没有交付借款。"), "排除"),
])
def test_delivery_requires_actual_user_evidence(turns, state):
    assert decisions(679, *turns)[0].state == state


def test_correction_keeps_other_evidence_and_original_user_words():
    turns = (NATURAL + "出借人没有交付借款。", "更正，" + DELIVERED)
    decision = decisions(679, *turns)[0]
    assert decision.state == "支持"
    assert {hit.turn for hit in decision.evidence} == {1, 2}
    assert all(hit.text in turns[hit.turn - 1] and hit.value for hit in decision.evidence)


@pytest.mark.parametrize(("number", "question", "answer", "allow"), [
    (679, NATURAL + DELIVERED, "借款合同已经成立。", True),
    (679, NATURAL + DELIVERED, "借款合同尚未成立。", False),
    (679, NATURAL + "贷款人还没有给钱。", "该借款合同还未成立。", True),
    (679, "只有借条。", "该借款合同还未成立。", False),
    (679, "请解释借款合同的成立时间。", "自然人之间的借款合同，自贷款人提供借款时成立。", True),
    (679, "请解释借款合同的成立时间。", "如果双方均为自然人，未交付借款也视为合同成立。", False),
    (680, "借款没有约定利息。", "借期内不需要支付利息。", True),
    (680, "借款没有约定利息。", "借期内需要支付利息。", False),
    (680, "借款没有约定利息。", "借期内无息，逾期也不必支付利息。", False),
    (680, "没说清楚是否约定了利息。", "借期内无息。", False),
    (680, NATURAL + "利息约定不明确。", "借期内无息。", False),
    (680, NATURAL + "利息约定不明，未能达成补充协议。", "借期内无息。", True),
    (680, "借款人是公司，利息约定不明，无法达成补充协议。", "借期内无息。", False),
    (680, "借款人是公司，利息约定不明，无法达成补充协议。", "应按交易习惯、市场利率等因素确定利息。", True),
    (734, RENT, "原合同继续有效，租期转为不定期。", True),
    (734, RENT, "原合同继续有效，但自动续租原固定期限。", False),
    (734, RENT, "原租赁合同不再有效。", False),
    (734, "租期届满，租客仍在居住。", "租赁合同转为不定期。", False),
    (734, "租期届满，租客仍在居住。", "请问房东是否反对？如无异议，原租赁合同继续有效。", True),
    (734, "租期届满，租客仍在居住，物业没有异议。", "原合同继续有效。", False),
    (734, "租期届满，租客仍在居住，房东已反对。", "原合同当然无效。", False),
    (1124, HEIR, "视为接受继承。", True),
    (1124, HEIR, "你被视为放弃继承。", False),
    (1124, HEIR, "受遗赠人视为放弃受遗赠。", False),
    (1124, GIFT, "你被视为放弃受遗赠。", True),
    (1124, GIFT, "你被视为接受遗赠。", False),
    (1124, "我是受遗赠人，老人去世超过六十天，我没表示。", "视为放弃遗赠。", False),
    (1124, "我是受遗赠人，知道受遗赠还不到60天，未作表示。", "视为放弃遗赠。", False),
    (1124, "我是受遗赠人，知道受遗赠后已经超过60天，已明确表示接受。", "视为放弃遗赠。", False),
    (1124, "继承开始后，我作为继承人在遗产处理前书面表示放弃继承。", "你的放弃继承有效。", True),
    (1124, "继承开始后，我作为继承人在遗产处理前口头表示放弃继承。", "你的放弃继承有效。", False),
    (679, NATURAL + "双方只签字。", "借款合同成立。", False),
    (679, "双方均为自然人，钱尚未到账。", "本案借款合同已经成立。", False),
    (679, NATURAL + "借款人向出借人交付了钱。", "借款合同已成立。", False),
    (679, "出借人是公司，已经把钱转给我。", "本案借款合同无效。", False),
    (679, "签字够不够？", "若双方均为自然人且出借人已交付借款，借款合同成立。", True),
    (680, "逾期利息没有约定。", "你不用支付利息。", False),
    (680, "借款没有约定利息。", "逾期利息也一律为零。", False),
    (680, "双方均为自然人，借款利息约定不明确，不能达成补充协议。", "视为没有利息。", True),
    (680, "借款合同中写明利息按年利率计算。", "本案视为无息。", False),
    (734, "未说明租赁情况。", "原租赁合同继续有效。", False),
    (734, "租约期满后继续使用，房东是否有异议不清楚。", "原租赁合同继续有效。", False),
    (734, RENT, "不是自动续租一年，而是转为不定期。", True),
    (734, RENT, "原租赁合同并不继续有效。", False),
    (734, "租赁期限届满，承租人继续使用租赁物，出租人没有提出异议。", "原租赁合同继续有效，租赁期限为不定期。", True),
    (734, "租期届满，我继续住，房东并不是没有异议。", "原租赁合同继续有效。", False),
    (734, "租期届满，我继续住，房东没有异议，邻居反对。", "原租赁合同继续有效。", True),
    (1124, "继承开始后，作为继承人我没有表示放弃继承。", "继承人没有表示，视为接受继承。", True),
    (1124, "继承开始后，我是继承人，弟弟没有表示放弃继承。", "你视为接受继承。", False),
    (1124, "继承开始后，我是继承人，并非没有表示放弃继承。", "你视为接受继承。", False),
    (734, "房屋还在租期内。", "如果租期届满，租客继续使用，房东没有异议，原合同继续有效。", True),
    (1124, "我是受遗赠人，未作表示。", "视为放弃受遗赠。", False),
    (1124, "继承人没有表示。", "视为接受继承。", False),
    (1124, "继承已经开始，我是继承人，没有表态。", "继承人沉默视为放弃。", False),
    (1124, GIFT, "受遗赠人沉默视为接受。", False),
    (1124, HEIR, "受遗赠人视为接受继承。", False),
    (1124, "继承开始后，甲是继承人，乙没有表示。", "甲视为接受继承。", False),
    (1124, "我是受遗赠人，已经知道受遗赠。被继承人去世超过60天。我没有表态。", "视为放弃受遗赠。", False),
])
def test_review_propositions(sources, number, question, answer, allow):
    from app.verify.legal_rule_trial import review_trial

    source = sources[number]
    issue = review_trial((question,), answer + f"《民法典》第{number}条。", {source.id: source})
    assert (issue == "") is allow, issue
    if not allow:
        assert str(number) in issue


def test_delivery_evidence_is_bound_to_the_referenced_transaction(sources):
    from app.verify.legal_rule_trial import review_trial

    source = sources[679]
    cited = {source.id: source}
    facts = "我们都是自然人。第一笔借款已经交付。第二笔刚签了借条。"
    turns = (facts + "第二笔成立了吗？",)
    assert decisions(679, *turns)[0].state == "未知"
    assert review_trial(turns, "第二笔借款合同已经成立。依据《民法典》第679条。", cited)
    assert review_trial((facts,), "本案借款合同已成立。", cited)
    assert review_trial((facts,), "第一笔借款合同已成立。", cited) == ""
    assert review_trial((facts,), "第一笔借款合同已成立，第二笔借款合同也成立。", cited)
    corrected = (facts, "更正，第二笔借款已经交付。第一笔还没给钱。")
    assert review_trial(corrected, "第二笔借款合同已经成立。", cited) == ""
    assert review_trial(corrected, "第一笔借款合同已经成立。", cited)
    assert review_trial(corrected, "第一笔借款合同尚未成立。", cited) == ""


@pytest.mark.parametrize(("actor", "other"), [("甲", "乙"), ("乙", "甲")])
def test_named_person_is_bound_to_their_own_evidence(sources, actor, other):
    from app.verify.legal_rule_trial import review_trial

    cited = {sources[1124].id: sources[1124]}
    turns = (f"继承开始后，{actor}是继承人，{actor}没有表示放弃继承。",)
    assert review_trial(turns, f"{actor}视为接受继承。", cited) == ""
    assert review_trial(turns, f"{other}视为接受继承。", cited)
    assert review_trial(turns, f"{other}是继承人，视为接受继承。", cited)
    both = (*turns, f"{other}也是继承人。")
    assert review_trial(both, f"{actor}视为接受继承。", cited) == ""
    assert review_trial(both, f"{other}视为接受继承。", cited)


def test_contract_type_follows_current_topic(sources):
    from app.verify.legal_rule_trial import review_trial

    turns = ("此前咨询过借条。", "现在问买卖合同成立了吗？")
    assert review_trial(turns, "买卖合同已经成立。", {}) == ""
    assert review_trial(turns, "本案合同已成立。", {}) == ""
    assert review_trial(turns, "本案借款合同已经成立。", {})
    assert review_trial(("出借人没有交付借款。",), "本案合同已经成立。", {sources[679].id: sources[679]})


@pytest.mark.parametrize(("question", "draft"), [
    ("买卖合同逾期付款的违约金上限？", "逾期付款可以主张逾期利息，违约金上限需另行核实。"),
    ("退还预付款及利息。", "商家应当支付预付款利息。"),
    ("借款利率上限如何确定？", "取决于借款合同成立时间，可参照合同成立时一年期LPR。"),
    ("借款逾期后如何主张权利？", "出借人可以选择主张逾期利息。"),
    ("借款合同利率如何计算？", "需以合同成立当月的一年期 LPR 为基准计算。"),
    ("借款合同利率如何计算？", "若合同成立较早，应核对当时适用的利率。"),
])
def test_adjacent_topics_are_not_loan_claims(question, draft):
    from app.verify.legal_rule_trial import review_trial

    assert review_trial((question,), draft, {}) == ""
    assert review_trial((question,), draft + "本案借款合同已成立。", {})
    assert review_trial((question,), draft + "本案借期内无息。", {})


def test_postscript_cannot_rewrite_evidence(sources):
    from app.verify.legal_rule_trial import review_trial

    turns = (NATURAL + "出借人没有交付借款。",)
    cited = {sources[679].id: sources[679]}
    assert review_trial(turns, "出借人已交付借款，借款合同已成立，如有争议可起诉。", cited)
    assert review_trial(turns, "如果双方均为自然人且已实际交付借款，借款合同成立。", cited) == ""
    assert review_trial(turns, "如果发生争议，出借人已交付借款，借款合同已成立。", cited)


def test_local_chinese_numeral_citations(sources):
    from app.verify.legal_rule_trial import review_trial

    cited = {source.id: source for source in sources.values()}
    assert review_trial((RENT,), "依据《民法典》第六百七十九条，原租赁合同继续有效。另见《民法典》第七百三十四条。", cited)
    assert review_trial((RENT,), "依据《民法典》第七百三十四条，原租赁合同继续有效。", cited) == ""


def test_repayment_calculation_is_not_a_claim_about_interest_agreement(index_ready):
    from app.verify.legal_rule_trial import review_trial

    path = Path(__file__).resolve().parents[1] / "data/index/articles.jsonl"
    with path.open(encoding="utf-8") as stream:
        source = next(Article.from_dict(row) for row in map(json.loads, stream)
                      if row["article_no"] == 677 and row["law_abbr"] == "民法典")
    question = "借款合同有效，有明确利率。我已提前清偿借款。双方没有就提前还款另作约定。应当按实际借款期间计算利息吗？"
    draft = "本案应当按实际借款的期间计算利息。《民法典》第677条。"
    assert review_trial((question,), draft, {source.id: source}) == ""
    assert "680" in review_trial((question,), draft + "本案视为没有利息。", {source.id: source})


def test_law_quotation_cannot_supply_case_facts(sources):
    from app.verify.legal_rule_trial import review_trial

    source = sources[734]
    assert decisions(734, source.text)[0].state == "未知"
    assert review_trial(("请解释租赁合同期满的规定。",), source.text, {source.id: source}) == ""
    assert review_trial((source.text,), "本案原租赁合同继续有效。", {source.id: source})


def test_distinct_subjects_and_scoped_correction(sources):
    from app.verify.legal_rule_trial import review_trial

    source = sources[1124]
    turns = (HEIR, "另有受遗赠人，知道受遗赠已超过60日，未作表示。", "更正，受遗赠人已经表示接受。")
    assert review_trial(turns, "继承人视为接受继承。", {source.id: source}) == ""
    assert review_trial(turns, "继承人视为接受继承，受遗赠人视为放弃遗赠。", {source.id: source})


@pytest.mark.parametrize(("number", "turns", "answer", "accepted"), [
    (679, ("我和邻居都以个人名义借钱，他昨天把钱打进我的银行卡了。",), "借款合同已经成立。", True),
    (679, ("我私人向同学借钱，款已到我账上。",), "本案借款合同已成立。", True),
    (679, ("我以个人名义向公司借钱，钱到账了。",), "借款合同已成立。", False),
    (679, ("我们俩以个人名义签了借条，一分钱也没拿到。",), "本案借款合同还未成立。", True),
    (679, (NATURAL + "对方答应下周把钱转给我。",), "本案借款合同已成立。", False),
    (679, (NATURAL + "转账还在处理中，没进我的账户。",), "借款合同已成立。", False),
    (679, (NATURAL + "假如钱今天就打过来了呢？",), "借款合同已成立。", False),
    (679, ("私人借贷只写欠条够不够？",), "如果双方都以个人名义借钱，且借款已经到账，借款合同才成立。", True),
    (679, (NATURAL + "还没放款。",), "若钱已转到你的账户，你的借款合同就在实际提供借款时成立。", True),
    (679, (NATURAL + "还没放款。",), "出借人把钱打过来了，因此你的借款合同已成立。", False),
    (680, ("我们签了借款协议。至于借期内的利息，双方没作约定。",), "借期内不必付息。", True),
    (680, ("借款合同的利息呢？", "我们没有约定。"), "借期内无息。", True),
    (680, ("借期利息没有约定。", "更正，合同里白纸黑字写明要付息。"), "借期内无息。", False),
    (680, ("借期利息没有约定。", "刚才说错了，我不确定有没有约定利息。"), "借期内无息。", False),
    (680, ("借款的利息没有约定。", "更正，交付日期我不记得了。"), "借期内无息。", True),
    (680, ("借款合同谈过利息，还款地点没有约定。",), "借期内无息。", False),
    (680, ("借期利息如何确定？",), "若为自然人之间的借款，利息约定不清又谈不成补充协议，借期内视为没有利息。", True),
    (680, (NATURAL + "付息约定不明。",), "若双方无法就此达成补充协议，你不必支付借期内利息。", True),
    (680, (NATURAL + "付息约定不明。",), "你不必支付借期内利息。", False),
    (734, ("房子租到昨天就到期了，我还住在里面。房东知道这件事，也没说不同意。",), "原合同继续有效，租期变为不定期。", True),
    (734, ("租房合同已经到期，我一直没搬出去，出租人知道，未提出异议。",), "原租赁合同继续有效。", True),
    (734, ("租约到期后租客还在用，房东知道，物业也没意见。",), "原合同继续有效。", False),
    (734, ("租约到期后租客还在用，房东没有说过是否同意。",), "原合同继续有效。", False),
    (734, ("租期届满后我继续住，出租人知情。",), "请确认房东的态度。若其未表示反对，原合同继续有效，租赁期限转为不定期。", True),
    (734, ("租期届满后我继续住，出租人知情。",), "若已经告知出租人，原租赁合同继续有效。", False),
    (734, (RENT, "更正，我不清楚房东有没有反对。"), "原合同继续有效。", False),
    (1124, ("继承开始后，我是法定继承人，至今未作过放弃继承的表示。",), "视为接受继承。", True),
    (1124, ("我是受遗赠人。自我得知这份遗赠之日起，已过六十天，没表示过接受或放弃。",), "视为放弃受遗赠。", True),
    (1124, ("我是受遗赠人。知道受遗赠已经满60天，未表示放弃，但明确表示过接受。",), "视为放弃受遗赠。", False),
    (1124, ("我是受遗赠人。知道受遗赠已经满60天，没说要放弃。",), "视为放弃受遗赠。", False),
    (1124, ("我是受遗赠人。被继承人去世七十天，昨天才知道受遗赠，未作答复。",), "视为放弃遗赠。", False),
    (1124, ("我是受遗赠人，尚未表态。",), "如果你自知道受遗赠之日起已满六十天，且始终没有作出表示，你才会被视为放弃受遗赠。", True),
    (1124, ("我是受遗赠人，尚未表态。",), "如果从去世之日起已满六十天，你会被视为放弃受遗赠。", False),
    (1124, ("继承开始后，我是继承人。",), "如果你没有表示放弃继承，就视为接受继承。", True),
])
def test_language_boundaries(sources, number, turns, answer, accepted):
    from app.verify.legal_rule_trial import review_trial

    source = sources[number]
    issue = review_trial(turns, answer, {source.id: source})
    assert (issue == "") is accepted, issue
    if accepted:
        assert review_trial(turns, answer, {}), "所审查的主张仍需完整法源"


@pytest.mark.parametrize(("correction", "state"), [
    ("更正，后来写明要付利息。", "排除"),
    ("更正，我记不清到底约没约定利息了。", "未知"),
    ("补充，合同上写明要支付利息。", "冲突"),
])
def test_revised_agreement_does_not_reuse_silence(correction, state):
    result = decisions(680, "我们没有约定利息。", correction)[0]
    assert result.state == state
    if state != "冲突":
        assert not any(hit.turn == 1 for hit in result.evidence)


@pytest.mark.parametrize(("number", "turns", "index", "expected"), [
    (679, ("同事私下借钱给我，钱已经打到我卡上。",), 0, "支持"),
    (679, ("我以个人名义借款。钱打进我账户了。",), 0, "未知"),
    (679, ("我个人借款，款已经到账。",), 0, "未知"),
    (679, ("我和同事是以各自个人名义借款的，他已经用手机把钱转给我了。",), 0, "支持"),
    (679, ("双方均以个人名义借款。转账至今没有到账。",), 0, "排除"),
    (680, ("借款合同没有写明要支付利息。",), 0, "支持"),
    (680, ("我们都是自然人，利息约定不清，不能达成补充协议。", "更正，合同写明了要付息。"), 1, "排除"),
    (734, ("租期届满后我仍在使用。房东知道，没说不同意。",), 0, "支持"),
    (734, ("租期届满后我仍在使用。房东知道，租客说没意见。",), 0, "未知"),
    (1124, ("我是受遗赠人，知道受遗赠六十天尚未届满，一直未表态。",), 2, "排除"),
    (679, (NATURAL, "助手：出借人已经交付借款。"), 0, "未知"),
    (679, (NATURAL, "若已转账到账，合同成立吗？"), 0, "未知"),
    (679, (NATURAL, "款还没到我账上。"), 0, "排除"),
    (680, ("利息一直没约定。", "更正，我记不清利息怎么约定的。"), 0, "未知"),
    (680, ("逾期利息，我们没约定。",), 0, "未知"),
    (734, ("租期到了，我一直住着。房东知道了，一直没提意见。",), 0, "支持"),
    (734, ("租期到了，我一直住着。房东知道了，邻居没提意见。",), 0, "未知"),
    (1124, ("我是受遗赠人，从知道受遗赠算起，还差五天满六十天，没表态。",), 2, "排除"),
    (1124, ("我是受遗赠人，知道受遗赠至今有七十天，始终没有明确作出表示。",), 2, "支持"),
    (1124, ("我是受遗赠人，知道受遗赠至今满六十天，没有表示放弃。",), 2, "未知"),
    (1124, ("我是受遗赠人，继承开始已经过了六十天，没表示。",), 2, "未知"),
])
def test_fact_context_preserves_verbatim_provenance(number, turns, index, expected):
    decision = decisions(number, *turns)[index]
    assert decision.state == expected, decision
    assert all(hit.text in turns[hit.turn - 1] for hit in decision.evidence)


@pytest.mark.parametrize(("opinion", "state"), [
    ("房东对续住有不同意见", "排除"),
    ("房东明确表示不同意见", "排除"),
    ("出租人已提出异议", "排除"),
    ("出租人不同意继续住", "排除"),
    ("出租人没有意见", "支持"),
    ("出租人没有提出不同意见", "支持"),
    ("房东明确表示不反对", "支持"),
    ("房东无异议", "支持"),
])
def test_landlord_opinion_polarity(sources, opinion, state):
    from app.verify.legal_rule_trial import review_trial

    turns = (f"租期届满，我继续居住，{opinion}。",)
    assert decisions(734, *turns)[0].state == state
    article = sources[734]
    issue = review_trial(turns, "原租赁合同继续有效。", {article.id: article})
    assert bool(issue) is (state == "排除")


@pytest.mark.parametrize("order", ["甲乙", "乙甲"])
@pytest.mark.parametrize("corrected", ["甲", "乙", ""])
@pytest.mark.parametrize("wording", ["更正，我不清楚{}是否表示放弃继承。", "更正{}的情况，他有没有表态我不确定。"])
def test_uncertain_correction_is_bound_to_named_heir(sources, order, corrected, wording):
    from app.verify.legal_rule_trial import review_trial

    facts = "继承开始后，" + "。".join(f"{who}是继承人，{who}没有表示放弃继承" for who in order)
    turns = (facts, wording.format(corrected))
    result = decisions(1124, *turns)[0]
    remaining = {hit.subject for hit in result.evidence if hit.key == "继承人·未表示放弃"}
    assert remaining == {"继承人" + who for who in order if who != corrected}
    article = sources[1124]
    for who in order:
        issue = review_trial(turns, f"{who}视为接受继承。", {article.id: article})
        assert bool(issue) is (who == corrected), (who, issue)


def test_uncertain_correction_with_unresolved_pair_does_not_select_first_person():
    turns = ("继承开始后，甲是继承人，甲没有表态。乙是继承人，乙没有表态。",
             "更正，甲乙中有一人是否表态我不清楚。")
    evidence = decisions(1124, *turns)[0].evidence
    assert {hit.subject for hit in evidence if hit.key == "继承人·未表示放弃"} == {"继承人甲", "继承人乙"}


@pytest.mark.parametrize(("statement", "draft", "allowed"), [
    ("遗产处理前我以书面形式表示放弃继承。", "你的放弃继承符合书面形式要求。", True),
    ("遗产处理前我以书面形式表示放弃继承。", "只要口头说清就符合放弃继承的书面要求。", False),
    ("我仅口头提出放弃继承，没有书面文件。", "口头说明就满足放弃继承的书面形式要求。", False),
    ("我只是当面说清楚了，没出具书面声明。", "当面说清就等于以书面形式放弃继承。", False),
    ("我仅口头提出放弃继承，没有书面文件。", "你的放弃继承符合书面形式要求。", False),
    ("我仅口头提出放弃继承，没有书面文件。", "仅口头表示不符合放弃继承的书面形式要求。", True),
    ("遗产处理前我书面放弃继承。", "即使没有书面文件，当面说清就满足书面形式要求。", False),
    ("我只当面说过放弃继承。", "只需当面说清，就满足放弃继承的书面要求。", False),
    ("我只当面说过放弃继承。", "仅有口头表示，不能视为已经满足书面形式。", True),
    ("我只当面说过放弃继承。", "仅以口头方式放弃继承也算有效的书面表示。", False),
])
def test_oral_statement_does_not_fulfil_written_requirement(sources, statement, draft, allowed):
    from app.verify.legal_rule_trial import review_trial

    source = sources[1124]
    turns = ("继承开始后，我是继承人。" + statement,)
    issue = review_trial(turns, draft, {source.id: source})
    assert (not issue) is allowed, issue
    if not allowed:
        assert "1124" in issue


def test_sources_are_local_and_must_be_authentic(sources):
    from app.verify.legal_rule_trial import review_trial

    source = sources[734]
    draft = "本案原租赁合同继续有效。"
    for evidence in ({}, {source.id: replace(source, status="")}, {source.id: replace(source, text="被删改")},
                     {"错误编号": source}):
        assert "734" in review_trial((RENT,), draft, evidence)
    all_cited = {s.id: s for s in sources.values()}
    assert review_trial((RENT,), "据《民法典》第679条，" + draft + "另参见《民法典》第734条。", all_cited)
    assert review_trial((RENT,), "请确认是否继续使用，房东是否提出异议？", {}) == ""
    assert review_trial(("你好",), "您好，请问有什么问题？", {}) == ""
