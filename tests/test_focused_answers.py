"""Contracts for the opt-in citation and corrective prompting experiment."""

import json
from types import SimpleNamespace

import pytest

from app.loop.evidence import EvidencePool
from app.loop.protocol import Decision, build_system_prompt
from app.loop.focused import answer_feedback, evidence_block, review_fields, stage_retry


@pytest.fixture(autouse=True)
def focus(monkeypatch):
    monkeypatch.setenv("CIVIL_QA_FAIR", "1")
    monkeypatch.setenv("CIVIL_QA_FOCUSED", "1")


def test_actions_still_separate_and_legacy_opt_out(monkeypatch):
    loop = build_system_prompt()
    fixed = build_system_prompt(pipeline=True)
    assert loop.split("\n\n", 2)[2] == fixed.split("\n\n", 2)[2]
    assert "submit_plan" in loop and "submit_plan" not in fixed
    assert "basis" in fixed and "6 条" in fixed
    monkeypatch.delenv("CIVIL_QA_FOCUSED")
    assert "basis" not in build_system_prompt()
    assert review_fields(SimpleNamespace()) == {}


def test_plan_is_never_added_as_a_citation():
    d = Decision("submit_answer", {"basis": ["《民法典》第123条"], "answer": "仅有这句话。"})
    assert d.answer == "仅有这句话。" and not d.citation_args


def test_overlimit_rewrite_is_not_a_replay():
    messages = [{"role": "user", "content": "案情与条文"}]
    retry = SimpleNamespace(step="too_many_refs", checks=["refs:12", "too_many_refs:9"], feedback="旧指令")
    feedback = answer_feedback(retry, 6, can_search=False)
    assert "9 条" in feedback and "6 条" in feedback and "旧指令" not in feedback
    d = Decision("submit_answer", {"answer": "不应重复"}, raw="不应重复")
    stage_retry(messages, d, retry, feedback)
    assert "不应重复" not in str(messages) and messages[-1]["content"] == feedback
    assert "案情与条文" in str(messages)


def test_numeric_and_missing_are_distinct():
    res = SimpleNamespace(
        step="number_anchor",
        checks=["number_anchor_failed"],
        feedback="旧反馈",
        fact_number_count=2,
        source_number_count=1,
    )
    assert "法定" in answer_feedback(res, 6, can_search=False)
    assert review_fields(res) == dict(fact_number_count=2, source_number_count=1)
    res.step = "no_citation"
    assert "不能追加检索" in answer_feedback(res, 6, can_search=False)
    assert "补查" in answer_feedback(res, 6, can_search=True)


def test_trace_keeps_pipeline_visibility():
    pool = EvidencePool()
    pool.items["a"] = SimpleNamespace(id="a", score=1, article_no=1, render=lambda _: "证据甲")
    events = []
    block = evidence_block(pool, SimpleNamespace(event=lambda kind, **kw: events.append((kind, kw))))
    assert "证据甲" in block and events[0][1]["kept"] == ["a"]
    assert json.dumps(events)
