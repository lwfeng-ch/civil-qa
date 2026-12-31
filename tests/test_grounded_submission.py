"""Offline regression tests for two independent post-trial submission options."""
import json
from types import SimpleNamespace

import pytest

from app.config import Config
from app.corpus.parser import Article
from app.loop import focused
from app.loop.engine import Engine
from app.loop.pipeline import FixedPipeline
from app.loop.protocol import Decision, parse_decision
from app.retrieval.hybrid import SearchHit
from app.verify.verdict import VerdictResult

RETRY = "CIVIL_QA_BASIS_RETRY"
SHAPE = "CIVIL_QA_ANSWER_SHAPE"
PROFILE = ("CIVIL_QA_FAIR", "CIVIL_QA_FOCUSED", "CIVIL_QA_GROUNDED")
REF = "《示例法》第1条"
BODY = f"依{REF}，应当核对合同约定。"
EMPTY = {"tool": "submit_answer", "args": {"basis": [REF]}}
MISPLACED = json.dumps({**EMPTY, "answer": BODY}, ensure_ascii=False)


@pytest.fixture(autouse=True)
def grounded_profile(monkeypatch, tmp_path):
    for flag in PROFILE:
        monkeypatch.setenv(flag, "1")
    for flag in (SHAPE, RETRY):
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.setenv("CIVIL_QA_TRACE_DIR", str(tmp_path))


def retry_messages(args, step="empty"):
    messages = []
    verdict = VerdictResult("retry", step=step, checks=["empty_answer"])
    focused.stage_retry(messages, Decision("submit_answer", args, "原稿"), verdict, "原反馈")
    return messages


@pytest.mark.parametrize("disabled", [None, *PROFILE])
def test_inactive_options_preserve_raw_decision_and_feedback(monkeypatch, disabled):
    if disabled:
        monkeypatch.setenv(RETRY, "1")
        monkeypatch.setenv(SHAPE, "1")
        monkeypatch.delenv(disabled)
    assert parse_decision(MISPLACED) == Decision("submit_answer", EMPTY["args"], MISPLACED)
    assert retry_messages(EMPTY["args"]) == [
        {"role": "assistant", "content": "原稿"},
        {"role": "user", "content": "原反馈"},
    ]


@pytest.mark.parametrize("args", [
    {}, {"basis": "字符串"}, {"basis": [{}]}, {"basis": [REF], "answer": ""},
    {"basis": [REF], "answer_正文": BODY}, {"basis": [REF], "extra": True},
])
def test_retry_is_exclusive_to_basis_only_empty_submissions(monkeypatch, args):
    monkeypatch.setenv(RETRY, "1")
    assert retry_messages(args)[-1]["content"] == "原反馈"
    assert retry_messages(EMPTY["args"], "number_anchor")[-1]["content"] == "原反馈"
    assert parse_decision(MISPLACED).answer == ""


@pytest.mark.parametrize("raw", [
    MISPLACED + "附文", "说明" + MISPLACED, MISPLACED + MISPLACED,
    "```json\n" + MISPLACED + "\n```", "[" + MISPLACED + "]", MISPLACED[:-1],
    MISPLACED.replace('"answer":', '"answer":"先前的回答","answer":'),
    MISPLACED.replace('"basis":', '"basis":[],"basis":'),
    MISPLACED.replace('"basis":', '"answer":"其他正文","basis":'),
    MISPLACED.replace('"basis":', '"answer_正文":"其他正文","basis":'),
    MISPLACED.replace('"tool":', '"action":"search_knowledge","tool":'),
    json.dumps({**EMPTY, "answer": BODY, "other": "正文"}),
    json.dumps({**EMPTY, "args": {"basis": [{}]}, "answer": BODY}),
    json.dumps({**EMPTY, "answer": " "}),
    json.dumps({**EMPTY, "answer": [BODY]}),
    json.dumps({**EMPTY, "answer": "［验收反馈］请重写。" + BODY}),
])
def test_ambiguous_or_repaired_envelopes_cannot_yield_a_valid_answer(monkeypatch, raw):
    monkeypatch.setenv(SHAPE, "1")
    decision = parse_decision(raw)
    assert not decision.valid and decision.error_kind == "bad_shape"


def test_shape_is_independent_and_preserves_the_original(monkeypatch):
    monkeypatch.setenv(SHAPE, "1")
    decision = parse_decision(MISPLACED)
    assert decision.valid and decision.raw == MISPLACED and decision.answer == BODY
    assert decision.args == {"basis": [REF], "answer": BODY}
    assert decision.repair_layer == "answer_shape"
    normal = parse_decision(json.dumps({"tool": decision.tool, "args": decision.args}))
    assert normal.args == decision.args and not normal.repair_layer
    assert retry_messages(EMPTY["args"])[-1]["content"] == "原反馈"


@pytest.mark.parametrize("orchestrator", [Engine, FixedPipeline])
@pytest.mark.parametrize(("body", "misplaced", "failure"), [
    (None, False, "empty_answer"),
    (BODY, False, ""),
    (BODY, True, ""),
    (BODY + "应支付832元。", True, "number_anchor_failed"),
    ("依《示例法》第99条，必须支付。", True, "anchor_blocking"),
    ("应当核对合同约定。", True, "no_citation"),
])
def test_retry_budget_and_original_verifier(monkeypatch, orchestrator, body, misplaced, failure):
    monkeypatch.setenv(RETRY, "1")
    if misplaced:
        monkeypatch.setenv(SHAPE, "1")
    cfg = Config()
    cfg.loop.verify_max_retries = 3
    article = Article("示例法", "示例法", 1, "一", "当事人应当核对合同约定。")
    catalog = SimpleNamespace(
        search=lambda *a, **kw: [SearchHit(article, 1.0, "bm25")],
        get={article.id: article}.get,
        exists=lambda law, no: (law, no) == ("示例法", 1),
    )
    sent, events = [], []

    def decide(messages, runtime):
        if not runtime.evidence.items:
            return Decision("submit_plan", {"queries": ["核对合同"]})
        sent.append(messages[-1]["content"])
        obj = {**EMPTY, "args": dict(EMPTY["args"])}
        if len(sent) > 1 and body:
            target = obj if misplaced else obj["args"]
            target["answer"] = body
        decision = parse_decision(json.dumps(obj, ensure_ascii=False))
        decision.args.update(_prompt_tokens=100, _completion_tokens=35)
        return decision

    result = orchestrator(cfg, catalog, SimpleNamespace(decide=decide)).run(
        "合同纠纷要核对什么？", trace_source="eval", on_event=events.append
    )
    checks = [e for e in events if e["event"] == "verify"]
    assert checks[0]["checks"] == ["empty_answer"]
    assert "args.answer" in sent[1] and "args.basis" in sent[1]
    assert len(sent) == result.attempts == len(checks)
    if orchestrator is FixedPipeline:
        assert next(e["feedback"] for e in events if e["event"] == "retry") == sent[1][:300]
    if misplaced:
        assert any(e.get("repair_layer") == "answer_shape" for e in events if e["event"] == "decision")
    if failure:
        assert len(sent) == 1 + cfg.loop.verify_max_retries
        assert all(failure in e["checks"] for e in checks[1:])
        assert result.status == "give_up" and not result.citations and REF not in result.answer
    else:
        assert result.status == "passed" and len(sent) == 2 and BODY in result.answer
        assert [c.article_id for c in result.citations] == [article.id]
