"""Synthetic checks for scoped case quotations and same-clause statutory numbers."""
import pytest

from app.config import VerifyConfig
from app.corpus.parser import Article
from app.verify.anchor import run_anchor
from app.verify.verdict import Verifier


@pytest.fixture(autouse=True)
def focused(monkeypatch):
    monkeypatch.setenv("CIVIL_QA_FOCUSED", "1")
    monkeypatch.setenv("CIVIL_QA_FAIR", "1")
    monkeypatch.delenv("CIVIL_QA_NUMBER_QUESTION_EXEMPT", raising=False)


class Stub:
    def __init__(self, source):
        articles = [Article(law="民法典", law_abbr="民法典", article_no=n, article_no_cn=str(n), text=text)
                    for n, text in [(1, source), (2, "另一项条文。")]]
        self.by_no = {a.article_no: a for a in articles}
        self.by_id = {a.id: a for a in articles}

    def get(self, key):
        return self.by_id.get(key)

    def exists(self, law, n):
        return law == "民法典" and n in self.by_no


def verify(question, answer, source="示例条文。"):
    stub = Stub(source)
    return Verifier(stub, VerifyConfig(number_anchor=True)).verify(
        answer, set(stub.by_id), True, question
    )


def test_event_years_only_accept_dated_question_events(monkeypatch):
    q = "双方2018年签署了买卖合同。"
    ans = "双方2018年签订的合同。"
    monkeypatch.delenv("CIVIL_QA_EVENT_YEARS", raising=False)
    assert verify(q, ans).missing_numbers == ["2018年"]
    monkeypatch.setenv("CIVIL_QA_EVENT_YEARS", "1")
    result = verify(q, ans)
    assert result.fact_number_count == 1 and not result.missing_numbers
    assert verify(q, ans + "合同生效的法定年份为2018年。").missing_numbers == ["2018年"]
    assert verify("接上题。", ans).missing_numbers == ["2018年"]
    monkeypatch.setenv("CIVIL_QA_FOCUSED", "0")
    assert verify(q, ans).missing_numbers == ["2018年"]


def test_quote_audit_and_mixed_occurrences(monkeypatch):
    q = "我儿子12岁，付了670元，可以退吗？"
    claim = "你提到：“我儿子12岁”。你提到：“付了670元”。"
    result = verify(q, claim+"请核对《民法典》第1条。")
    assert result.passed and result.fact_number_count == 2 and result.source_number_count == 0
    monkeypatch.setenv("CIVIL_QA_NUMBER_QUESTION_EXEMPT", "1")
    again = verify(q, claim+"《民法典》第1条规定上限为670元。")
    assert again.step == "number_anchor" and again.missing_numbers == ["670元"]
    assert again.fact_number_count == 2


@pytest.mark.parametrize("question,answer", [
    ("我付了670元", "你提到：“我付了671元”。"),
    ("我付了1670元", "你提到：“670元”。"),
    ("我付了670元", "你提到：“我付了670万元”。"),
    ("我付了670元", "你提到：“我付了670元”，这就是法定数额。"),
    ("我付了670元", "根据法律，你提到：“我付了670元”。"),
    ("我付了670元", "法定上限为670元。"),
    ("我付了670元吗？", "你提到：“我付了670元吗”。"),
    ("法律规定我必须支付670元", "你提到：“法律规定我必须支付670元”。"),
    ("我交了25%", "你提到：“我交了25%”。"),
    ("我欠款3年", "你提到：“我欠款3年”。"),
    ("如果我付了670元", "你提到：“我付了670元”。"),
    ("我没付670元", "你提到：“付670元”。"),
    ("我支付了670元以上", "你提到：“我支付了670元以上”。"),
    ("我收到670元", "你提到：“我收到670元”\n这就是法定数额。"),
    ("我收到670元", "你提到：“我收到670元”。法定额度为650\n元。"),
    ("收到670元即可免赔", "你提到：“收到670元即可免赔”。"),
])
def test_no_legal_or_changed_fact_exemption(question, answer):
    result = verify(question, answer+"请核对《民法典》第1条。")
    assert result.step == "number_anchor" and result.missing_numbers


@pytest.mark.parametrize("disabled", ["CIVIL_QA_FOCUSED", "CIVIL_QA_FAIR"])
def test_default_unchanged(monkeypatch, disabled):
    monkeypatch.delenv(disabled)
    result = verify("我付了700元", "你提到：“我付了700元”。《民法典》第1条规定3年。", "期限为三年。")
    assert result.missing_numbers == ["700元", "3年"]
    assert result.fact_number_count == result.source_number_count == 0


@pytest.mark.parametrize("source,number", [
    ("期限为三年。", "3年"), ("满十二周岁。", "12周岁"), ("等待两个月。", "2个月"),
    ("经过九十日。", "90日"), ("按百分之二十。", "20%")
])
def test_chinese_number_matched_to_local_article(source, number):
    result = verify("", f"《民法典》第1条规定{number}。", source)
    assert result.passed and result.source_number_count == 1 and result.fact_number_count == 0


@pytest.mark.parametrize("source,number", [
    ("期限为十三年。", "3年"), ("期限为三年。", "4年"), ("期限为三年。", "3天"),
    ("期限为三年。", "36个月"), ("第九十日。", "90日"), ("二〇二五年一月三日。", "3日"),
    ("期限为三年半。", "3年"), ("利率为百分之二点五。", "2%"), ("按百分之二十。", "2%"),
    ("期限为三年。", "1,003年"), ("期限为三年。", "-3年"), ("累计三百元。", "300元"),
    ("二〇二五年。", "5年"), ("三分之一年。", "1年"), ("一年。", "1年半"),
    ("三年。", "1/3年"), ("三年。", "1／3年"), ("三年。", "1⁄3年"), ("三年。", "1∕3年"),
    ("三年。", "2至3年"), ("三年。", "二到3年"), ("三年。六个月。", "3年零6个月"),
    ("三年。六个月。", "3年又6个月"),
])
def test_reject_unsupported_or_ambiguous_number(source, number):
    assert verify("", f"《民法典》第1条规定{number}。", source).step == "number_anchor"


def test_source_must_be_locally_cited_and_in_pool():
    source = "期限为三年。"
    r = verify("", "《民法典》第1条另述。《民法典》第2条期限为3年。", source)
    assert r.missing_numbers == ["3年"]
    stub = Stub(source)
    r = run_anchor("《民法典》第1条为3年。", stub, {"《民法典》#第2条"})
    assert r.missing_numbers == ["3年"]
    r = verify("", "《民法典》第1条与《民法典》第2条规定3年。", source)
    assert r.missing_numbers == ["3年"]
    r = verify("", "《民法典》第1条规定3年。未引用却声称3年。", source)
    assert r.missing_numbers == ["3年"] and r.source_number_count == 1


def test_fact_still_requires_real_citation():
    assert verify("我付了300元", "你提到：“我付了300元”。").step == "no_citation"
