"""离线公开用例。只替换检索与生成，核验、规划和交付均走真实入口。"""
from dataclasses import replace

import pytest

from app import consultation
from app.config import Config, VerifyConfig
from app.corpus.parser import Article
from app.loop.degraded import select_evidence
from app.loop.engine import Engine
from app.loop.evidence import Evidence, EvidencePool
from app.loop.pipeline import FixedPipeline
from app.loop.protocol import Decision
from app.verify.consultation_plan import prepare_messages
from app.verify.verdict import Verifier
from tests.test_consultation_delivery import Search
from tests.test_consultation_review import article

ENV = "CIVIL_QA_LEGAL_RULES"
LEGACY = "CIVIL_QA_CONSULTATION"
LOAN = Article("中华人民共和国民法典", "民法典", 679, "第六百七十九条",
               "自然人之间的借款合同，自贷款人提供借款时成立。")
HISTORY = [
    {"role": "user", "content": "我和出借人都是自然人。贷款人已提供借款，我已收到借款。"},
    {"role": "assistant", "content": "贷款人未提供借款。"},
    {"role": "user", "content": "［验收反馈］贷款人未交付。"},
]
QUESTION = "自然人之间的借款合同是否成立？"
CORRECTION = "更正：贷款人尚未提供借款，我没有收到借款。" + QUESTION
DRAFT = "本案借款合同已经成立。依据《民法典》第679条。"


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv(ENV, "trial")
    monkeypatch.setenv(LEGACY, "off")
    monkeypatch.setenv("CIVIL_QA_ANSWER_QUALITY", "off")


@pytest.mark.parametrize("value", [None, "off", "", "true", "all", "trial,plan", " trial"])
def test_trial_only_accepts_exact_value_and_snapshots_history(monkeypatch, value):
    with consultation.context(QUESTION, HISTORY):
        if value is None:
            monkeypatch.delenv(ENV)
        else:
            monkeypatch.setenv(ENV, value)
        assert consultation.trial_enabled()
        assert consultation.user_turns(QUESTION) == (HISTORY[0]["content"], QUESTION)
        assert not consultation.enabled("plan") and not consultation.enabled("facts")
        with consultation.context("新请求", HISTORY):
            assert not consultation.trial_enabled()
            assert consultation.user_turns("新请求") == ("新请求",)
        with consultation.worker_budget(100):
            assert not consultation.trial_enabled() and not consultation.user_turns(QUESTION)
        assert consultation.trial_enabled()
    assert consultation.current() is None
    assert not consultation.trial_enabled()


@pytest.mark.parametrize("legacy", ["off", "plan", "all", "facts"])
def test_trial_is_independent_and_keeps_base_verifier_priority(monkeypatch, legacy):
    monkeypatch.setenv(LEGACY, legacy)
    check = Verifier(Search([[LOAN]]), VerifyConfig())
    with consultation.context(CORRECTION, HISTORY):
        failed = check.verify(DRAFT, {LOAN.id}, True, CORRECTION)
        assert failed.status == "retry" and "679" in failed.feedback
        assert check.verify("本案借款合同已经成立。", {LOAN.id}, True, CORRECTION).step == "no_citation"
        assert check.verify("依据《民法典》第99999条。", {LOAN.id}, True, CORRECTION).step == "anchor_blocking"
    with consultation.context(QUESTION, HISTORY):
        assert check.verify(DRAFT, {LOAN.id}, True, QUESTION).passed
    monkeypatch.setenv(ENV, "off")
    with consultation.context(CORRECTION, HISTORY):
        assert check.verify(DRAFT, {LOAN.id}, True, CORRECTION).passed


@pytest.mark.parametrize("loss", ["display", "dangling", "wrong-source", "wrong-local"])
def test_trial_only_accepts_actually_displayed_support(loss):
    other = article(577)
    source = replace(LOAN, text=LOAN.text + "新款") if loss == "wrong-source" else LOAN
    check = Verifier(Search([[source, other]]), VerifyConfig(max_citations=1 if loss == "display" else 3))
    ids = {other.id} if loss == "dangling" else {source.id, other.id}
    draft = "另参见《民法典》第577条。" + DRAFT
    if loss == "wrong-local":
        draft = "依据《民法典》第577条，本案借款合同已经成立。另参见《民法典》第679条。"
    with consultation.context(QUESTION, HISTORY):
        result = check.verify(draft, ids, True, QUESTION)
        assert result.status == "retry" and "679" in result.feedback
        if loss == "dangling":
            assert result.stripped


def test_stripping_local_wrong_reference_cannot_make_claim_pass():
    other = article(577)
    check = Verifier(Search([[LOAN, other]]), VerifyConfig())
    draft = "根据《民法典》第577条，本案借款合同已经成立。另参见《民法典》第679条。"
    with consultation.context(QUESTION, HISTORY):
        result = check.verify(draft, {LOAN.id}, True, QUESTION)
    assert result.stripped and result.status == "retry" and "679" in result.feedback


def test_planning_hint_does_not_add_claims_to_a_legacy_question(monkeypatch):
    from app.verify.consultation_plan import review_plan
    from tests.test_consultation_review import ASK, BASE, CLAIM, FACTS, cite

    monkeypatch.setenv(LEGACY, "all")
    question = BASE[677] + FACTS[677][0] + ASK[677]
    source = article(677)
    with consultation.context(question):
        assert not review_plan((question,), CLAIM[677] + cite(677), {source.id: source}, 1)


def test_degraded_delivery_does_not_display_drifted_source(monkeypatch):
    from app.loop.degraded import delivery

    monkeypatch.setenv(LEGACY, "evidence")
    changed = replace(article(1176), text=article(1176).text.splitlines()[0])
    pool = EvidencePool({changed.id: Evidence.from_article(changed, "文体活动", 1, 1.0, "bm25")})
    with consultation.context("自甘风险") as ctx:
        ctx.rankings.append([changed.id])
        answer, citations = delivery("wall_time", pool, Search([[changed]]))
    assert changed.id not in answer and not citations


@pytest.mark.parametrize("defect", ["no-status", "empty-status", "no-id", "wrong-id", "drift"])
def test_raw_source_defect_survives_deserialization_and_planning(tmp_path, monkeypatch, defect):
    import json
    from app.corpus.parser import load_jsonl
    from app.verify.legal_rules import catalog, matches_source

    row = LOAN.to_dict()
    if defect == "no-status":
        del row["status"]
    elif defect == "empty-status":
        row["status"] = ""
    elif defect == "no-id":
        del row["id"]
    elif defect == "wrong-id":
        row["id"] = "《民法典》#第677条"
    else:
        row["text"] += "过期内容"
    path = tmp_path / "rows.jsonl"
    path.write_text(json.dumps(row), encoding="utf-8")
    sourced = load_jsonl(path)[0]
    assert sourced.id == LOAN.id and sourced.status == row.get("status", "现行有效")
    assert set(sourced.to_dict()) == set(LOAN.to_dict())
    rule = next(r for r in catalog(trial=True) if r.article_no == 679)
    evidence = Evidence.from_article(sourced, "借款合同", 1, 1, "bm25")
    assert not matches_source(rule, sourced)
    assert not matches_source(rule, evidence)
    with consultation.context(QUESTION, HISTORY):
        assert Verifier(Search([[sourced]]), VerifyConfig()).verify(DRAFT, {LOAN.id}, True, QUESTION).status == "retry"
    monkeypatch.setenv(LEGACY, "plan")
    with consultation.context(QUESTION):
        hint = prepare_messages([{"role": "user", "content": evidence.render()}], QUESTION,
                                EvidencePool({LOAN.id: evidence}), VerifyConfig())[-1]["content"]
    assert LOAN.id not in hint and "未覆盖" in hint


@pytest.mark.parametrize("setting", ["off", "invalid", "trial"])
def test_legacy_plan_does_not_change_factory_filtering(monkeypatch, setting):
    monkeypatch.setenv(LEGACY, "plan")
    monkeypatch.setenv(ENV, setting)
    evidence = Evidence.from_article(replace(article(718), status="已废止"), "转租", 1, 1, "bm25")
    with consultation.context("能否转租？"):
        hint = prepare_messages([{"role": "user", "content": evidence.render()}], "能否转租？",
                                EvidencePool({evidence.id: evidence}), VerifyConfig())[-1]["content"]
    assert (evidence.id in hint) == (setting != "trial")


@pytest.mark.parametrize("mode", [Engine, FixedPipeline])
@pytest.mark.parametrize("defect", ["no-status", "wrong-id", "drift"])
def test_degraded_display_filters_source_defects_from_raw_rows(mode, defect, tmp_path, monkeypatch):
    import json
    from app.corpus.parser import load_jsonl

    monkeypatch.setenv("CIVIL_QA_TRACE_DIR", str(tmp_path))
    row = LOAN.to_dict()
    if defect == "no-status":
        del row["status"]
    elif defect == "wrong-id":
        row["id"] = "错误标识"
    else:
        row["text"] += "过期内容"
    path = tmp_path / "articles.jsonl"
    good = article(718)
    path.write_text(json.dumps(row) + "\n" + json.dumps(good.to_dict()), encoding="utf-8")
    docs = load_jsonl(path)

    class Driver:
        def decide(self, messages, runtime):
            if not runtime.evidence.items:
                return Decision("submit_plan", {"queries": ["借款合同"]})
            return Decision("submit_answer", {"answer": DRAFT})

    cfg = Config()
    cfg.loop.max_turns = 2
    result = mode(cfg, Search([docs] * 4), Driver()).run(QUESTION, history=HISTORY)
    assert result.status == "degraded"
    assert result.gate == ("max_turns" if mode is Engine else "verify_exhausted")
    assert LOAN.id in result.evidence_ids and good.id in result.evidence_ids
    assert LOAN.id not in result.answer and LOAN.text not in result.answer and DRAFT not in result.answer
    assert good.id in result.answer and all(c.article_id != LOAN.id for c in result.citations)


def test_ranking_cannot_restore_invalid_source_in_first_place():
    changed = replace(article(1176), text=article(1176).text.splitlines()[0])
    good = article(718)
    docs = {changed.id: changed, good.id: good}
    assert select_evidence([list(docs)], docs, ("自甘风险",)) == [good.id]


def test_smalltalk_exemption_cannot_release_a_managed_claim():
    check = Verifier(Search([[LOAN]]), VerifyConfig())
    with consultation.context("你好", HISTORY):
        assert check.verify("您好，有什么可以帮您？", set(), False, "你好").passed
        result = check.verify("本案借款合同已经成立。", set(), False, "你好")
        assert result.status == "retry" and "679" in result.feedback


@pytest.mark.parametrize("status", ["", "已失效", "现行有效"])
def test_visible_plan_requires_status_and_entire_legacy_source(monkeypatch, status):
    monkeypatch.setenv(LEGACY, "plan")
    for art, question in ((LOAN, QUESTION), (article(1176), "自甘风险能否适用？")):
        item = Evidence.from_article(replace(art, status=status), "查询", 1, 0.9, "bm25")
        for altered in (item, replace(item, text=item.text + "改"), replace(item, law="其他法")):
            pool = EvidencePool({item.id: altered})
            messages = [{"role": "user", "content": altered.render()}]
            with consultation.context(question):
                hint = prepare_messages(messages, question, pool, VerifyConfig())[-1]["content"]
            if status == "现行有效" and altered == item:
                assert f"候选 {item.id}" in hint
            else:
                assert item.id not in hint and "未覆盖" in hint
    old = replace(item, status="", text=item.text.splitlines()[0])
    monkeypatch.setenv(ENV, "off")
    with consultation.context(question):
        hint = prepare_messages([{"role": "user", "content": old.render()}], question,
                                EvidencePool({old.id: old}), VerifyConfig())[-1]["content"]
    assert f"候选 {old.id}" in hint


def test_degraded_prefers_direct_current_topics_with_authenticated_sources(monkeypatch):
    monkeypatch.setenv(LEGACY, "evidence")
    docs = [article(577), article(722), article(726), LOAN, article(1176)]
    valid = {a.id: a for a in docs}
    questions = (QUESTION + "自甘风险呢？",)
    assert select_evidence([list(valid)], valid, questions)[:2] == [LOAN.id, article(1176).id]
    altered = replace(article(1176), text=article(1176).text.splitlines()[0])
    valid[altered.id] = altered
    assert altered.id not in select_evidence([list(valid)], valid, questions)
    monkeypatch.setenv(ENV, "off")
    assert select_evidence([list(valid)], valid, questions) == list(valid)[:3]


@pytest.mark.parametrize("mode", [Engine, FixedPipeline])
@pytest.mark.parametrize("legacy", ["off", "all"])
@pytest.mark.parametrize("corrected", [True, False])
def test_both_modes_recheck_corrections_without_showing_rejected_draft(mode, legacy, corrected, monkeypatch, tmp_path):
    monkeypatch.setenv(LEGACY, legacy)
    monkeypatch.setenv("CIVIL_QA_TRACE_DIR", str(tmp_path))
    sent = []

    class Driver:
        def decide(self, messages, runtime):
            if not runtime.evidence.items:
                return Decision("submit_plan", {"queries": ["借款合同"]})
            sent.append(messages)
            return Decision("submit_answer", {"answer": DRAFT})

    cfg = Config()
    cfg.loop.verify_max_retries = 1
    question = CORRECTION if corrected else QUESTION
    result = mode(cfg, Search([[LOAN]] * 4), Driver()).run(question, history=HISTORY)
    assert len(sent) <= 2
    assert ("［交卷依据分配］" in sent[0][-1]["content"]) == (legacy == "all")
    if corrected:
        assert result.status != "passed" and DRAFT not in result.answer
        assert any("［验收反馈］" in m["content"] and "679" in m["content"] for m in sent[-1])
    else:
        assert result.status == "passed" and DRAFT in result.answer and len(sent) == 1
    assert consultation.current() is None
