"""公平对照实验的动作边界、真实引证、拒答及其历史兼容性。"""
from __future__ import annotations

import json

import pytest

from app.config import load_config
from app.loop import pipeline
from app.loop.engine import Engine
from app.loop.pipeline import FixedPipeline
from app.loop.protocol import Decision, build_system_prompt, parse_decision, retrieval_question
from app.retrieval.hybrid import Retriever
from app.retrieval.understanding import analyze_with_history
from app.verify.verdict import DISCLAIMER, VerdictResult


@pytest.fixture(autouse=True)
def fair(monkeypatch, tmp_path):
    monkeypatch.setenv("CIVIL_QA_FAIR", "1")
    monkeypatch.setenv("CIVIL_QA_TRACE_DIR", str(tmp_path))


@pytest.fixture(scope="module")
def retrieval(index_ready):
    cfg = load_config()
    cfg.retrieval.vector_enabled = cfg.retrieval.rerank_enabled = False
    return cfg, Retriever(cfg)


class Scripted:
    def __init__(self, *turns):
        self.turns = turns
        self.sent = []

    def decide(self, messages, runtime):
        self.sent.append(list(messages))
        item = self.turns[len(self.sent) - 1]
        if isinstance(item, Decision):
            return item
        body = item(runtime) if callable(item) else item
        return parse_decision(json.dumps({"tool": "submit_answer", "args": {"answer": body}}))


def test_fair_policy_common_and_fixed_has_no_planning():
    loop = build_system_prompt()
    fixed = build_system_prompt(pipeline=True)
    assert loop.split("\n\n", 2)[2] == fixed.split("\n\n", 2)[2]
    for name in ("submit_plan", "search_knowledge"):
        assert name in loop and name not in fixed
    assert "submit_answer" in fixed
    for line in loop.splitlines():
        if line.startswith("{"):
            assert parse_decision(line).valid


def test_legacy_snapshot_is_available(monkeypatch):
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v5")
    prior = build_system_prompt("v5")
    assert prior != build_system_prompt()
    monkeypatch.delenv("CIVIL_QA_FAIR")
    assert build_system_prompt() == build_system_prompt(pipeline=True) == prior


@pytest.mark.parametrize("bad", ["［协议纠偏］请检查格式。", "[验收反馈] 请修改。", {"answer": "正文"}])
def test_internal_messages_or_nested_answers_are_not_valid(bad):
    assert not Decision("submit_answer", {"answer": bad}).valid


def test_transport_is_separate_from_protocol(monkeypatch, retrieval):
    monkeypatch.setattr(pipeline.time, "sleep", lambda _: None)
    err = Decision("", valid=False, transport_error=True)
    driver = Scripted(err, err, err)
    result = FixedPipeline(*retrieval, driver=driver).run("违约如何追责？")
    assert result.gate == "transport_failure" and result.rounds == 3
    assert result.evidence_ids and not result.citations and not result.attempts
    assert driver.sent[0] == driver.sent[1] == driver.sent[2]


def test_fixed_action_only_corrected_once(retrieval):
    request = Decision("submit_plan", {"queries": ["违约责任"]})
    driver = Scripted(request, request)
    result = FixedPipeline(*retrieval, driver=driver).run("违约如何追责？")
    assert result.status == "give_up" and result.gate == "pipeline_limit"
    assert result.rounds == 2 and result.attempts == 0
    assert not result.citations and DISCLAIMER in result.answer
    assert "协议纠偏" not in result.answer and "submit_plan" not in result.answer


def test_follow_up_search_once_and_separate_retry_budgets(retrieval, monkeypatch):
    cfg, retriever = retrieval
    monkeypatch.setattr(cfg.loop, "verify_max_retries", 2)
    monkeypatch.setattr(cfg.loop, "max_turns", 5)
    seen = []
    original = pipeline.search_recorded

    def record(retriever, query, **kwargs):
        seen.append((query, kwargs))
        return original(retriever, query, **kwargs)

    monkeypatch.setattr(pipeline, "search_recorded", record)
    previous = "房东要求租客提前搬走，合同还未到期。"
    history = [
        {"role": "user", "content": "前一个不同的话题"},
        {"role": "user", "content": previous, "other": "额外字段"},
        {"role": "assistant", "content": "助手的猜测"},
    ]
    q = "那怎么办？"
    assert retrieval_question("如何办理继承？", history) == "如何办理继承？"
    assert retrieval_question("那换个话题，如何办理继承？", history) == "那换个话题，如何办理继承？"

    def cite(runtime):
        ev = next(iter(runtime.evidence.items.values()))
        return ev.id.replace("#", "") + "规定：" + ev.text

    driver = Scripted(
        Decision("search_knowledge", {"query": "补查"}),
        "没有引用的断言。",
        "捏造的《民法典》第9999条。",
        cite,
    )
    result = FixedPipeline(cfg, retriever, driver=driver).run(q, history=history)
    assert len(seen) == 1
    query, opts = seen[0]
    assert query == f"{q} {previous}" and opts["question"] == q
    assert opts["intent"].to_dict() == analyze_with_history(q, history).to_dict()
    assert driver.sent[0][-2] == {"role": "user", "content": f"用户问题：{q}"}
    assert "submit_plan" not in str(driver.sent) and "额外字段" not in str(driver.sent)
    assert result.rounds == 4 and result.attempts == 3
    assert result.status == "passed" and len(result.citations) == 1
    assert result.citations[0].article_id in result.evidence_ids
    assert "9999" not in result.answer and DISCLAIMER in result.answer


@pytest.mark.parametrize("retries", [0, 1, 2])
def test_rejected_citations_never_in_final_result(retrieval, monkeypatch, retries):
    cfg, retriever = retrieval
    monkeypatch.setattr(cfg.loop, "verify_max_retries", retries)
    driver = Scripted(*(["不应交付的草稿"] * (1 + retries)))
    fixed = FixedPipeline(cfg, retriever, driver=driver)
    rejected = VerdictResult(status="retry", answer="不应交付的草稿", citations=[object()], step="support_gate")
    monkeypatch.setattr(fixed.verifier, "verify", lambda *args, **kwargs: rejected)
    result = fixed.run("违约如何追责？")
    assert len(driver.sent) == result.attempts == 1 + retries
    assert result.status == "give_up" and result.checks == ["retry_exhausted"]
    assert result.evidence_ids and not result.citations
    assert "不应交付的草稿" not in result.answer and "第" not in result.answer


def test_empty_search_legitimate_refusal(retrieval, monkeypatch):
    monkeypatch.setattr(pipeline, "search_recorded", lambda *a, **kw: ([], {}))
    driver = Scripted("抱歉，我无法回答这个问题。")
    result = FixedPipeline(*retrieval, driver=driver).run("违约如何追责？")
    assert len(driver.sent) == 1 and result.status == "give_up"
    assert "legitimate_refusal" in result.checks and not result.citations


@pytest.mark.parametrize("runner", [FixedPipeline, Engine])
def test_scope_and_smalltalk_unchanged(retrieval, runner):
    driver = Scripted("你好！")
    app = runner(*retrieval, driver=driver)
    assert app.run("醉驾判几年？").status == "blocked"
    result = app.run("你好")
    assert result.status == "passed" and "smalltalk_exempt" in result.checks
    assert len(driver.sent) == 1 and not result.citations
