import pytest

from app.config import VerifyConfig
from app.corpus.parser import Article
from app.verify.anchor import check_numbers, extract_refs
from app.verify.repeal import check_law, normalize_law_name
from app.verify.verdict import Verifier, is_no_answer_claim, is_smalltalk, out_of_scope


def make_article(no: int, text: str) -> Article:
    return Article(
        law="中华人民共和国民法典",
        law_abbr="民法典",
        article_no=no,
        article_no_cn=str(no),
        text=text,
    )


class StubRetriever:
    def __init__(self, arts):
        self.arts = {a.article_no: a for a in arts}
        self.by_no = self.arts
        self.by_id = {a.id: a for a in arts}

    def exists(self, law_abbr: str, no: int) -> bool:
        a = self.arts.get(no)
        return a is not None and a.law_abbr == law_abbr

    def get(self, article_id: str):
        return self.by_id.get(article_id)


ART_577 = make_article(
    577,
    "当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、采取补救措施或者赔偿损失等违约责任。",
)
ART_586 = make_article(586, "当事人可以约定一方向对方给付定金作为债权的担保。定金合同自实际交付定金时成立。")
ART_587 = make_article(587, "债务人履行债务的，定金应当抵作价款或者收回。")


@pytest.fixture
def retriever():
    return StubRetriever([ART_577, ART_586, ART_587])


# ---------------- 引用抽取 ----------------

def test_extract_strict_ref():
    refs = extract_refs("根据《民法典》第五百七十七条规定，应当承担违约责任。")
    assert len(refs) == 1
    assert refs[0].no == 577
    assert refs[0].kind == "strict"


def test_extract_arabic_ref():
    refs = extract_refs("《民法典》第 577 条")
    assert refs[0].no == 577


def test_internal_cross_reference_is_exempt():
    # 条文内部的「本法第X条」是原文内容，不是模型主张，必须豁免
    refs = extract_refs("依照本法第五百零九条的规定处理。")
    assert refs == []


def test_bare_ref_detected():
    refs = extract_refs("依据第五百八十六条，定金合同自交付时成立。")
    assert len(refs) == 1
    assert refs[0].kind == "bare"
    assert refs[0].no == 586


# ---------------- 时效守卫 ----------------

@pytest.mark.parametrize("law", ["合同法", "中华人民共和国合同法", "《合同法》"])
def test_repealed_law(law):
    hit = check_law(law)
    assert hit is not None
    assert hit.successor == "民法典"


def test_effective_law():
    assert check_law("中华人民共和国民法典") is None


def test_normalize_law_name():
    assert normalize_law_name("《中华人民共和国民法典》") == "民法典"


# ---------------- 数值锚定 ----------------

def test_number_found():
    assert check_numbers("三十日内提出", ["应当在三十日内提出"]) == []


def test_number_conversion_month_to_day():
    # 回答写「一个月」，条文写「三十日」，属同义换算，不应误杀
    assert check_numbers("一个月内提出", ["应当在三十日内提出"]) == []


def test_number_missing():
    assert check_numbers("赔偿50万元", ["赔偿十万元"]) == ["50万元"]


# ---------------- 判定树 ----------------

def test_empty_answer():
    v = Verifier(StubRetriever([ART_577]), VerifyConfig())
    res = v.verify("", evidence_ids=set(), ever_searched=True)
    assert res.status == "retry"
    assert res.step == "empty"


def test_refusal_without_search():
    v = Verifier(StubRetriever([ART_577]), VerifyConfig())
    res = v.verify("抱歉，我无法回答。", evidence_ids=set(), ever_searched=False)
    assert res.status == "retry"
    assert res.step == "no_answer"


def test_legitimate_refusal():
    v = Verifier(StubRetriever([ART_577]), VerifyConfig())
    res = v.verify("现有语料中未找到相关条文，无法回答。", evidence_ids=set(), ever_searched=True)
    assert res.status == "give_up"


def test_fabricated_article_blocked(retriever):
    v = Verifier(retriever, VerifyConfig())
    res = v.verify(
        "根据《民法典》第9999条规定，应当赔偿。<ref id=\"《民法典》#第9999条\"/>",
        evidence_ids={"《民法典》#第577条"},
        ever_searched=True,
    )
    assert res.status == "retry"
    assert res.step == "anchor_blocking"


def test_dangling_ref_stripped(retriever):
    v = Verifier(retriever, VerifyConfig())
    res = v.verify(
        "依据<ref id=\"《民法典》#第586条\"/>与<ref id=\"《民法典》#第577条\"/>，可以主张权利。",
        evidence_ids={"《民法典》#第577条"},
        ever_searched=True,
    )
    assert res.status == "pass"
    assert res.stripped
    assert [c.article_id for c in res.citations] == ["《民法典》#第577条"]


def test_pass_with_valid_citation(retriever):
    v = Verifier(retriever, VerifyConfig())
    res = v.verify(
        "可以要求继续履行。<ref id=\"《民法典》#第577条\"/>",
        evidence_ids={"《民法典》#第577条"},
        ever_searched=True,
    )
    assert res.status == "pass"
    assert len(res.citations) == 1


def test_smalltalk_exempt(retriever):
    v = Verifier(retriever, VerifyConfig())
    res = v.verify("我是民事法律问答助手。", evidence_ids=set(), ever_searched=False, question="你是谁？")
    assert res.status == "pass"
    assert res.citations == []


def test_scope_guard():
    assert out_of_scope("醉驾会被判刑吗") == "刑事法律问题"
    assert out_of_scope("定金和订金有什么区别") is None


def test_shanghai():
    assert is_smalltalk("你好")
    assert not is_no_answer_claim("对方应当承担违约责任")


def test_too_many_refs_is_pushed_back(retriever):
    """罗列整章条文不是论证：超过 max_refs 必须打回，而不是静默通过。"""
    v = Verifier(retriever, VerifyConfig(max_refs=2))
    ans = (
        '依据<ref id="《民法典》#第577条"/>、<ref id="《民法典》#第586条"/>、'
        '<ref id="《民法典》#第587条"/>，可以主张相应权利。'
    )
    res = v.verify(
        ans,
        evidence_ids={"《民法典》#第577条", "《民法典》#第586条", "《民法典》#第587条"},
        ever_searched=True,
    )
    assert res.status == "retry"
    assert res.step == "too_many_refs"
    assert any(c.startswith("too_many_refs:") for c in res.checks)


def test_refs_within_limit_pass(retriever):
    v = Verifier(retriever, VerifyConfig(max_refs=3))
    ans = '依据<ref id="《民法典》#第577条"/>、<ref id="《民法典》#第586条"/>，可以主张相应权利。'
    res = v.verify(
        ans, evidence_ids={"《民法典》#第577条", "《民法典》#第586条"}, ever_searched=True
    )
    assert res.status == "pass"
