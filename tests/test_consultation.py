"""离线候选的开关、真实轮次与双模式接线。"""

import pytest


ENV = "CIVIL_QA_CONSULTATION"


def test_features_fail_closed():
    from app import consultation as c

    assert c.features("all") == {"evidence", "deadline", "facts", "plan"}
    assert c.features(" plan ,facts ") == {"facts", "plan"}
    for value in (None, "", "off", "foo", "Facts", "plan,", "plan,plan", "plan,off", "all,plan", "facts,,plan"):
        assert not c.features(value)


def test_direct_call_and_nested_request_isolation(monkeypatch):
    from app import consultation as c

    monkeypatch.setenv(ENV, "facts,deadline")
    assert c.enabled("facts") and c.user_turns("这次") == ("这次",)
    history = [
        {"role": "user", "content": "原问"},
        {"role": "assistant", "content": "回答"},
        {"role": "system", "content": "流程"},
        {"role": "user", "content": "［验收反馈］材料"},
    ]
    with c.context("更正", history, deadline_ts=500) as outer:
        outer.rankings.append(["A", "B"])
        monkeypatch.setenv(ENV, "plan")
        assert c.enabled("facts") and c.user_turns("更正") == ("原问", "更正")
        assert c.deadline() == 500
        with pytest.raises(ValueError), c.context("另一问") as inner:
            assert inner.rankings == [] and c.user_turns("另一问") == ("另一问",)
            assert c.enabled("plan") and not c.deadline()
            raise ValueError
        assert c.current() is outer and outer.rankings == [["A", "B"]]
    assert c.current() is None and c.enabled("plan") and not c.deadline()


@pytest.mark.parametrize("mode_name", ["loop", "pipeline", "forced"])
def test_planning_uses_visible_copy_and_charges_actual_messages(monkeypatch, mode_name):
    from app.verify import consultation_plan
    from app import consultation as c
    from app.config import Config
    from app.loop.driver import estimate_tokens
    from app.loop.engine import Engine
    from app.loop.evidence import Evidence, EvidencePool
    from app.loop.gates import LoopState
    from app.loop.pipeline import FixedPipeline
    from app.loop.protocol import Decision
    from app.loop.trace import Tracer
    from tests.test_consultation_delivery import Search, article

    monkeypatch.setenv(ENV, "plan")
    cfg = Config()
    cfg.verify.max_refs = 2
    cfg.loop.history_pairs = 1
    qa_mode = FixedPipeline if mode_name == "pipeline" else Engine
    source = article(718, "出租人知道转租后六个月内未提出异议。")
    search = Search([[source]] * 4)
    sent = []
    prepared = []
    prompt = "［依据分配］先核对该条和适用条件。"

    # 隔离乙方的规则实现，验证三处实际发给驱动的消息和计量。
    def prepare(messages, question, pool, verify_cfg):
        assert verify_cfg.max_refs == 2 and question == "租房押金"
        assert c.user_turns(question) == ("较早提问", question)
        assert not any(m["content"] == prompt for m in messages)
        prepared.append(messages)
        return [*messages, {"role": "user", "content": prompt}]

    monkeypatch.setattr(consultation_plan, "prepare_messages", prepare)

    class Driver:
        def decide(self, messages, runtime):
            sent.append(messages)
            if not runtime.evidence.items:
                return Decision("submit_plan", {"queries": ["转租"]})
            return Decision("submit_answer", {"answer": "未证实的退稿文本"})

    qa = qa_mode(cfg, search, Driver())
    history = [{"role": "user", "content": "较早提问"}, {"role": "assistant", "content": "历史回复"}]
    if mode_name == "forced":
        import time
        from pathlib import Path

        state = LoopState(start_ts=time.time())
        pool = EvidencePool()
        pool.add_many([Evidence.from_article(source, "租房", 1, 1, "bm25")])
        messages = [{"role": "system", "content": "规则"}, *history, {"role": "user", "content": "租房押金"}]
        with c.context("租房押金", history):
            qa._force_answer(messages, "租房押金", pool, state, Tracer(Path("tests/_tmp/qa-p0/alpha-force.jsonl")), time.time(), 1)
        tokens = state.tokens
    else:
        result = qa.run("租房押金", history=history)
        assert "未证实的退稿文本" not in result.answer
        tokens = result.tokens
    assert sent and prepared and len(sent) == len(prepared)
    assert all(ms[-1]["content"] == prompt for ms in sent)
    assert tokens == sum(estimate_tokens(ms) for ms in sent)
    if mode_name != "pipeline":
        assert all(len(ms) <= 4 for ms in prepared)


@pytest.mark.parametrize("mode_name", ["loop", "pipeline"])
@pytest.mark.parametrize("feature", ["facts", "all"])
@pytest.mark.parametrize("corrected", [False, True])
def test_two_mode_facts_reverify_after_real_user_correction(monkeypatch, mode_name, feature, corrected):
    from app.config import Config
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline
    from app.loop.protocol import Decision
    from tests.test_consultation_delivery import Search, article

    monkeypatch.setenv(ENV, feature)
    monkeypatch.setenv("CIVIL_QA_ANSWER_QUALITY", "off")
    source = article(718, "出租人知道或者应当知道承租人转租，但是在六个月内未提出异议的，视为出租人同意转租。")
    draft = "本案应视为出租人同意转租。依据《民法典》第718条。"
    history = [
        {"role": "user", "content": "出租人早已知悉我的转租，距今已过七个月。出租人一直未提出异议。"},
        {"role": "assistant", "content": "出租人已经反对。"},
    ]
    q = ("更正：出租人在知悉当月已明确反对转租。" if corrected else "") + "转租能否据此视为同意？"
    sent = []

    class Driver:
        def decide(self, messages, runtime):
            sent.append(messages)
            if not runtime.evidence.items:
                return Decision("submit_plan", {"queries": ["转租"]})
            return Decision("submit_answer", {"answer": draft})

    mode = Engine if mode_name == "loop" else FixedPipeline
    cfg = Config()
    cfg.loop.verify_max_retries = 1
    events = []
    result = mode(cfg, Search([[source]] * 4), Driver()).run(q, history=history, on_event=events.append)
    assert len(sent) <= (3 if mode is Engine else 2)
    if corrected:
        assert result.status != "passed" and draft not in result.answer
        assert any("consultation_facts" in e.get("checks", []) for e in events)
    else:
        assert result.status == "passed" and draft in result.answer
        assert len(sent) == (2 if mode is Engine else 1)


@pytest.mark.parametrize("mode_name", ["loop", "pipeline"])
def test_scope_block_happens_before_candidates(monkeypatch, mode_name):
    from app.config import Config
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline
    from tests.test_consultation_delivery import Script, Search

    monkeypatch.setenv(ENV, "all")
    mode = Engine if mode_name == "loop" else FixedPipeline
    search, driver = Search([]), Script(mode)
    result = mode(Config(), search, driver).run("醉驾判几年？")
    assert result.status == "blocked" and not driver.calls and not search.calls


@pytest.mark.parametrize("mode_name", ["loop", "pipeline"])
def test_embedding_caller_deadline_takes_precedence(monkeypatch, mode_name):
    import time

    from app import consultation as c
    from app.config import Config
    from app.loop.engine import Engine
    from app.loop.pipeline import FixedPipeline
    from tests.test_consultation_delivery import Script, Search

    monkeypatch.setenv(ENV, "deadline")
    mode = Engine if mode_name == "loop" else FixedPipeline
    search, driver = Search([[]] * 4), Script(mode, TimeoutError())
    with c.context("原问", deadline_ts=time.time() - 1) as outer:
        result = mode(Config(), search, driver).run("租房押金")
        assert c.current() is outer
    assert result.gate == "wall_time" and not driver.calls and not search.calls


def test_plan_does_not_trim_before_verifier(monkeypatch):
    from app.config import Config
    from app.loop.engine import Engine
    from app.loop.protocol import Decision
    from tests.test_consultation_delivery import Search, article

    monkeypatch.setenv(ENV, "plan")
    monkeypatch.setenv("CIVIL_QA_REF_BUDGET", "1")
    cfg = Config()
    cfg.verify.max_refs = 1
    cfg.verify.max_citations = 1
    cfg.loop.verify_max_retries = 0
    docs = [article(1, "民事权益"), article(2, "民事关系")]
    raw = '民事权益受法律保护。<ref id="《民法典》#第1条"/><ref id="《民法典》#第2条"/>'

    class Driver:
        def decide(self, messages, runtime):
            if not runtime.evidence.items:
                return Decision("submit_plan", {"queries": ["民事权益"]})
            return Decision("submit_answer", {"answer": raw})

    events = []
    res = Engine(cfg, Search([docs]), Driver()).run("如何保护民事权益？", on_event=events.append)
    assert res.status != "passed" and raw not in res.answer
    assert any("too_many_refs:2" in e.get("checks", []) for e in events)
    assert not any(e["event"] == "ref_trim" for e in events)
