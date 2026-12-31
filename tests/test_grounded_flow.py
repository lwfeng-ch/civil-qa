from types import SimpleNamespace

import pytest

from app.verify.anchor import NUM_RE
from app.verify.grounded_numbers import unmatched

from app.loop.protocol import Decision, build_system_prompt
from app.verify.verdict import VerdictResult
from app.loop import grounded, focused


@pytest.fixture(autouse=True)
def grounded_mode(monkeypatch):
    for key in ("CIVIL_QA_FAIR", "CIVIL_QA_FOCUSED", "CIVIL_QA_GROUNDED"):
        monkeypatch.setenv(key, "1")


def test_shared_rules_and_switch(monkeypatch):
    loop = build_system_prompt()
    fixed = build_system_prompt(pipeline=True)
    assert "submit_plan" in loop and "submit_plan" not in fixed
    assert "金额复算" in fixed and loop.split("\n\n", 2)[2] == fixed.split("\n\n", 2)[2]
    monkeypatch.delenv("CIVIL_QA_GROUNDED")
    assert "金额复算" not in build_system_prompt() and not grounded.enabled()
    assert focused.ANSWER in build_system_prompt()


def test_calendar_not_fixed_and_decimal_not_approximate():
    sources = {"a": "1年或1个月。1000元。"}
    assert unmatched("365天、30日、1001元", sources, NUM_RE) == ["365天", "30日", "1001元"]
    assert not unmatched("1年，1个月，0.1万元", sources, NUM_RE)


def draft():
    first, second = "《民法典》#第1条", "《民法典》#第2条"
    decision = Decision("submit_answer", {"basis": [first, "《民法典》第二条"], "answer": "《民法典》第1条对应说明。"})
    res = VerdictResult("pass", answer=decision.answer, citations=[SimpleNamespace(article_id=first)])
    return decision, res, {first, second}


def test_missing_basis_only_requests_reconsideration():
    d, v, ids = draft()
    grounded.review(d, v, ids, 1)
    assert v.status == "retry" and v.step == "basis_gap" and "第2条" in v.feedback
    assert not v.citations and d.answer == "《民法典》第1条对应说明。"
    assert focused.review_fields(v)["omitted_basis"] == ["《民法典》#第2条"]


def test_optional_second_review_cannot_add_references():
    d, v, ids = draft()
    grounded.review(d, v, ids, 2)
    assert v.status == "pass" and len(v.citations) == 1 and v.answer == d.answer


@pytest.mark.parametrize("basis", [[], ["《民法典》第1条"], None, ["无依据"], ["《民法典》第8条"], [{}], ["第2条"]])
def test_unknown_not_requested(basis):
    d, v, ids = draft()
    d.args["basis"] = basis
    grounded.review(d, v, ids, 1)
    assert v.passed and not v.omitted_basis


def test_never_overrides_rejection():
    d, v, ids = draft()
    v.status = "retry"
    v.step = "number_anchor"
    v.missing_numbers = ["1899年", "3万元", "3万元"]
    grounded.review(d, v, ids, 1)
    assert v.step == "number_anchor"
    feedback = focused.answer_feedback(v, 6, can_search=False)
    assert "1899年" in feedback and "3万元" in feedback
    msg = []
    focused.stage_retry(msg, d, v, feedback)
    assert msg[0]["role"] == "assistant" and msg[-1]["role"] == "user"


def test_disabled_legacy(monkeypatch):
    d, v, ids = draft()
    monkeypatch.delenv("CIVIL_QA_GROUNDED")
    grounded.review(d, v, ids, 1)
    assert v.passed and "omitted_basis" not in focused.review_fields(v)


def test_omission_can_be_resolved():
    d, v, ids = draft()
    v.citations.append(SimpleNamespace(article_id="《民法典》#第2条"))
    grounded.review(d, v, ids, 1)
    assert v.passed and not v.omitted_basis


@pytest.mark.parametrize("mode", ["loop", "pipeline"])
def test_grounded_engine_trace_and_delivery(mode, tmp_path, index_ready):
    import json
    from app.config import load_config
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline
    from app.retrieval.hybrid import Retriever

    cfg = load_config()
    cfg.retrieval.vector_enabled = cfg.retrieval.rerank_enabled = False
    catalog = Retriever(cfg)
    seen = []

    class Script:
        def decide(self, messages, runtime):
            if not runtime.evidence.items:
                assert mode == "loop"
                return Decision("submit_plan", {"queries": ["定金合同", "违约责任"]})
            ids = list(runtime.evidence.items)[:2]
            seen.append(ids)
            body = "根据" + ids[0].replace("#", "") + "，应当核对合同约定及交付凭证。"
            basis = ids if len(seen) == 1 else ids[:1]
            args = {"basis": basis, "answer": body}
            return Decision(
                "submit_answer", args, json.dumps({"tool": "submit_answer", "args": args}, ensure_ascii=False)
            )

    cls = Engine if mode == "loop" else FixedPipeline
    events = []
    result = cls(cfg, retriever=catalog, driver=Script()).run(
        "定金未交付时，应当核实什么？", trace_dir=str(tmp_path), trace_source="eval", on_event=events.append
    )
    checks = [e for e in events if e["event"] == "verify"]
    assert len(checks) == 2 and checks[0]["omitted_basis"] == [seen[0][1]]
    assert checks[1]["status"] == "pass" and result.status == "passed"
    assert [c.article_id for c in result.citations] == [seen[0][0]]
