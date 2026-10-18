import time

from app.config import LoopConfig
from app.loop.gates import GateEvaluator, LoopState


def make_state(**kw) -> LoopState:
    s = LoopState(start_ts=time.time())
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def test_max_turns():
    ev = GateEvaluator(LoopConfig(max_turns=3))
    s = make_state(turn=3)
    r = ev.evaluate(s, time.time())
    assert r.triggered and r.name == "max_turns"


def test_wall_time():
    ev = GateEvaluator(LoopConfig(wall_time_s=10))
    s = make_state()
    r = ev.evaluate(s, s.start_ts + 11)
    assert r.triggered and r.name == "wall_time"


def test_token_budget():
    ev = GateEvaluator(LoopConfig(token_budget=100))
    r = ev.evaluate(make_state(tokens=101), time.time())
    assert r.triggered and r.name == "token_budget"


def test_action_budget():
    ev = GateEvaluator(LoopConfig(action_budget=2))
    r = ev.evaluate(make_state(actions=2), time.time())
    assert r.triggered and r.name == "action_budget"


def test_doom_repeats():
    ev = GateEvaluator(LoopConfig(doom_repeats=2))
    s = make_state()
    s.fingerprints.extend(["q:1", "q:1", "q:1"])
    r = ev.evaluate(s, time.time())
    assert r.triggered and r.name == "doom_repeats"


def test_doom_not_triggered_on_two():
    ev = GateEvaluator(LoopConfig(doom_repeats=2))
    s = make_state()
    s.fingerprints.extend(["q:1", "q:1"])
    assert not ev.evaluate(s, time.time()).triggered


def test_no_progress():
    ev = GateEvaluator(LoopConfig(no_progress_rounds=2))
    r = ev.evaluate(make_state(no_progress_rounds=2), time.time())
    assert r.triggered and r.name == "no_progress"


def test_all_clear():
    ev = GateEvaluator(LoopConfig())
    assert not ev.evaluate(make_state(turn=1), time.time()).triggered
