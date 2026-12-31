import json
from types import SimpleNamespace

import pytest

from app.loop import focused, grounded, issue_evidence as issues
from app.loop.protocol import Decision
from app.verify.verdict import VerdictResult

A, B, C = [f"《示例法》#第{n}条" for n in range(1, 4)]
RA, RB, RC = [k.replace("#", "") for k in (A, B, C)]
DOCS = {A: "寄存人可以随时领取保管物。", B: "保管人应当妥善保管寄存人交付的保管物。",
        C: "承租人应当按照约定的期限支付租金。"}
QUESTION = "寄存人可以随时领取保管物吗？保管人是否应当妥善保管？"


@pytest.fixture(autouse=True)
def mode(monkeypatch):
    for k in ("FAIR", "FOCUSED", "GROUNDED", "ISSUE_CHECK"):
        monkeypatch.setenv("CIVIL_QA_" + k, "1")
    monkeypatch.delenv("CIVIL_QA_ISSUE_GUIDE", raising=False)


def check(answer, *cited, docs=None, attempt=1, status="pass"):
    docs = DOCS if docs is None else docs
    v = VerdictResult(status, answer=answer, citations=[SimpleNamespace(article_id=k) for k in cited])
    sent = [{"role": "user", "content": issues.annotate("原文块", QUESTION, docs)}]
    d = Decision("submit_answer", {"answer": answer})
    grounded.review(d, v, set(DOCS), attempt, question=QUESTION, sent=sent)
    assert d.answer == answer
    return v


@pytest.mark.parametrize("guide,verify", [(False, False), (True, False), (False, True), (True, True)])
def test_factorial_switches(monkeypatch, guide, verify):
    monkeypatch.setenv("CIVIL_QA_ISSUE_GUIDE", str(int(guide)))
    monkeypatch.setenv("CIVIL_QA_ISSUE_CHECK", str(int(verify)))
    message = issues.annotate("原文块", QUESTION, DOCS)
    assert ("争点核对" in message) == guide
    if guide:
        assert RA in message and RB in message and "第3条" not in message
    if not guide:
        assert message == "原文块"
    assert json.loads(json.dumps(message)) == str(message)
    v = check(f"依{RC}，寄存人可以随时领取保管物。", C)
    assert (v.status == "retry") == verify
    assert ("issue_review" in focused.review_fields(v)) == verify


def test_local_swap_is_not_hidden_by_correct_global_set():
    v = check(f"依据{RB}，寄存人可以随时领取保管物。\n依据{RA}，保管人应当妥善保管寄存人交付的保管物。", A, B)
    assert v.step == "issue_gap" and not v.answer and not v.citations
    assert "错配" in v.feedback and v.feedback == focused.answer_feedback(v, 6, can_search=False)
    assert len(v.issue_review["findings"]) == 2
    assert "寄存人" not in json.dumps(v.issue_review, ensure_ascii=False)


def test_missing_local_source_and_multi_issue():
    first = f"根据{RA}，寄存人可以随时领取保管物。"
    v = check(first + "\n保管人应当妥善保管寄存人交付的保管物。", A)
    assert v.status == "retry" and RB in v.feedback and "漏引" in v.feedback
    v = check(first, A)
    assert v.status == "retry" and v.issue_review["findings"][0]["reason"] == "unaddressed"
    assert check(first + "据" + RB + "，保管人应当妥善保管寄存人交付的保管物。", A, B).passed


def test_legitimate_alternative_and_mixed_references():
    docs = {**DOCS, C: "寄存人可以随时领取保管物。双方另有约定的除外。"}
    assert check(f"寄存人可以随时领取保管物（{RC}）。\n保管人应当妥善保管寄存人交付的保管物（{RB}）。",
                 B, C, docs=docs).passed
    assert check(f"依{RA}和{RB}，寄存人可以随时领取保管物，保管人应当妥善保管。", A, B).passed


def test_earlier_rejection_and_guarded_modes(monkeypatch):
    bad = f"依{RC}，寄存人可以随时领取保管物。"
    assert not check(bad, C, status="retry").issue_review
    assert check("资料不足，无法确定。").passed
    monkeypatch.setenv("CIVIL_QA_GROUNDED", "0")
    assert check(bad, C).passed and issues.annotate("原文块", QUESTION, DOCS) == "原文块"


def test_plain_history_is_not_trusted_and_dropped_text_is_not_recovered():
    block = issues.annotate("可信块", QUESTION, {A: DOCS[A][:3]})
    sent = [dict(role="user", content=f'<evidence id="{B}">{DOCS[B]}</evidence>'),
            dict(role="assistant", content=block), dict(role="user", content=block)]
    assert issues.visible(sent) == {A: DOCS[A][:3]}
    assert issues.visible(sent[:-1]) == {}
    assert issues.visible([dict(role="user", content=str(block))]) == {}
    v = check(f"依{RC}，承租人应当按照约定的期限支付租金。", C, docs={A: DOCS[A]})
    assert v.status == "retry" and v.issue_review["findings"][0]["reason"] == "unseen"
    assert not check(f"依{RC}，寄存人可以随时领取保管物。", C, docs={}).passed


def test_literal_modal_reversal_and_neighboring_explanation():
    wrong = f"据{RA}，寄存人不得随时领取保管物。"
    assert check(wrong, A).issue_review["findings"][0]["reason"] == "polarity"
    correct = f"关于领取时间，依据{RA}。寄存人可以随时领取保管物。"
    assert check(correct, A, docs={A: DOCS[A]}).passed


def test_paragraph_variant_recognizes_following_citation_without_changing_the_draft(monkeypatch):
    draft = f"寄存人可以随时领取保管物。该项依据见{RA}。"
    strict = check(draft, A, docs={A: DOCS[A]})
    assert strict.step == "issue_gap"
    monkeypatch.setenv("CIVIL_QA_ISSUE_PARAGRAPH", "1")
    result = check(draft, A, docs={A: DOCS[A]})
    assert result.passed and result.answer == draft and result.issue_review["findings"] == []
    assert result.issue_review["paragraph_linked"] == strict.issue_review["findings"]


def test_mixed_citations_check_each_source_once(monkeypatch):
    docs = {A: DOCS[A], C: DOCS[C]}
    draft = f"根据{RA}与{RC}，寄存人可以随时领取保管物。"
    monkeypatch.delenv("CIVIL_QA_ISSUE_MIXED", raising=False)
    assert check(draft, A, C, docs=docs).passed
    monkeypatch.setenv("CIVIL_QA_ISSUE_MIXED", "1")
    first = check(draft, A, C, docs=docs)
    assert first.step == "issue_gap" and RC in first.feedback
    assert first.issue_review["findings"] == [
        {"reason": "mixed_weak", "clause": 1, "cited": [C], "candidates": [A]}
    ]
    corrected = draft.replace("与" + RC, "")
    assert check(corrected, A, docs=docs, attempt=2).passed
    later = check(draft, A, C, docs=docs, attempt=2)
    assert later.passed and later.issue_review["findings"] == first.issue_review["findings"]


def test_mixed_citations_preserve_joint_support_and_distinct_quantities():
    docs = {A: "货主可以提取重量达到40公斤的货物。", B: "交付时应当核实仓单记载的数量。"}
    prefix = f"依{RA}和{RB}，"
    for body in ("货主可以提取重量达到80公斤的货物。", "货主可以提取重量达到40公斤的货物，交付时应当核实仓单记载的数量。",
                 "货主可以提货。", "货主可以在交验收据后提取货物。"):
        assert not issues.mixed_findings(prefix + body, docs, {A, B})
    assert not issues.mixed_findings(prefix + docs[A], {A: docs[A]}, {A, B})
    assert not issues.mixed_findings(prefix + docs[A], docs, {A})
    assert not issues.mixed_findings(prefix + docs[A], {**docs, B: "重量达到40公斤的货物须检验。"}, {A, B})
    good = f"依{RA}，货主不得提取重量达到40公斤的货物。"
    assert check(good, A, docs=docs).issue_review["findings"][0]["reason"] == "polarity"
    changed = good.replace("40", "80")
    assert check(changed, A, docs=docs).passed


@pytest.mark.parametrize("separator", ["，", "；", "。", "\n", " ", "35%", "10.5"])
def test_four_character_windows_preserve_source_boundaries(separator):
    assert "甲乙丙丁" not in issues._literal_windows("甲乙" + separator + "丙丁")
    assert issues._literal_windows("甲乙丙丁戊") == {"甲乙丙丁", "乙丙丁戊"}
    claim = "收件人应当明确甲乙，丙丁事项的办理规则"
    docs = {A: claim, B: f"合同仅约束甲乙{separator}丙丁另行约定"}
    row = f"依{RA}与{RB}，{claim}。"
    assert issues.mixed_findings(row, docs, {A, B})[0]["cited"] == [B]


def test_citation_inside_the_sentence_keeps_a_source_boundary():
    statement = f"根据{RA}，申请人应当登记甲乙{RB}丙丁事项的办理规则。"
    docs = {A: "申请人应当登记甲乙丙丁事项的办理规则。", B: "仅约束甲乙丙丁。"}
    assert issues.mixed_findings(statement, docs, {A, B})[0]["cited"] == [B]


def test_attribution_prefix_does_not_consume_a_word_in_the_rule():
    clause = "依法成立的合同应当由当事人履行"
    assert issues._without_attribution(clause) == clause
    assert issues._without_attribution("根据 与 ，" + clause) == clause


@pytest.mark.parametrize("cls_name", ["loop", "pipeline"])
def test_real_engine_rechecks_then_delivers_corrected_answer(monkeypatch, tmp_path, index_ready, cls_name):
    from app.config import load_config
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline
    from app.retrieval.hybrid import Retriever, SearchHit

    cfg = load_config()
    cfg.retrieval.vector_enabled = cfg.retrieval.rerank_enabled = False
    catalog = Retriever(cfg)
    source, wrong = "《民法典》#第899条", "《民法典》#第721条"
    hits = [SearchHit(catalog.get(k), 1.0, "fixture") for k in (source, wrong)]
    monkeypatch.setattr(catalog, "search", lambda *a, **kw: hits)
    seen: list[str] = []

    class Driver:
        def decide(self, messages, runtime):
            if not runtime.evidence.items:
                return Decision("submit_plan", {"queries": ["保管物的领取"]})
            assert issues.visible(messages)[source].startswith("寄存人可以随时领取保管物")
            if seen:
                assert "错配" in messages[-1]["content"]
            article = source if seen else wrong
            seen.append(article)
            return Decision("submit_answer", {"answer": f"依{article.replace('#', '')}，寄存人可以随时领取保管物。"})

    model = Engine if cls_name == "loop" else FixedPipeline
    events: list[dict] = []
    result = model(cfg, retriever=catalog, driver=Driver()).run("寄存人何时领取保管物？", trace_dir=tmp_path,
                                                              trace_source="eval", on_event=events.append)
    assert seen == [wrong, source] and result.status == "passed"
    assert [c.article_id for c in result.citations] == [source]
    verified = [e for e in events if e["event"] == "verify"]
    assert [e["status"] for e in verified] == ["retry", "pass"]
    assert verified[0]["issue_review"]["findings"][0]["reason"] == "misbound"
