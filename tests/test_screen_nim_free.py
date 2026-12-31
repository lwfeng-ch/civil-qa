import httpx
import pytest
from types import SimpleNamespace

from scripts import screen_nim_free as screen


def test_select_fastest_keeps_control():
    models = screen.MODELS
    rows = [dict(model=m, passed=i >= 2, seconds=10-i) for i, m in enumerate(models)]
    assert screen.finalists(rows) == [models[0], models[-1], models[-2]]
    with pytest.raises(RuntimeError):
        screen.finalists(rows[::-1])


def test_only_official_endpoint_and_per_question_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(screen, "WORK", tmp_path)
    trial = SimpleNamespace(model=screen.MODELS[0], cap=1, calls=[])
    token = screen.ACTIVE.set(trial)
    try:
        req = httpx.Request("POST", screen.fair_profile.ENDPOINT+"/chat/completions", json={"model": trial.model})
        screen.before_request(req)
        screen.after_response(httpx.Response(200, json={"usage":{"prompt_tokens":3,"completion_tokens":5}}))
        assert trial.calls == [{"http":200, "input":3, "output":5}]
        with pytest.raises(screen.StopTrial):
            screen.before_request(req)
        assert (tmp_path / "pause").exists()
    finally:
        screen.ACTIVE.reset(token)


@pytest.mark.parametrize("status", [401, 402, 403, 429])
def test_halt_when_quota_or_authentication_fails(tmp_path, monkeypatch, status):
    monkeypatch.setattr(screen, "WORK", tmp_path)
    token = screen.ACTIVE.set(SimpleNamespace(calls=[{}]))
    try:
        screen.after_response(httpx.Response(status))
        assert (tmp_path / "pause").is_file()
    finally:
        screen.ACTIVE.reset(token)


@pytest.mark.parametrize("problem", ["endpoint", "method", "model", "paused"])
def test_unapproved_request_cannot_reach_transport(tmp_path, monkeypatch, problem):
    monkeypatch.setattr(screen, "WORK", tmp_path)
    trial = SimpleNamespace(model=screen.MODELS[0], cap=1, calls=[])
    if problem == "paused":
        (tmp_path / "pause").touch()
    url = "https://example.org" if problem == "endpoint" else screen.fair_profile.ENDPOINT + "/chat/completions"
    req = httpx.Request("GET" if problem == "method" else "POST", url,
                        json={"model": "other" if problem == "model" else trial.model})
    token = screen.ACTIVE.set(trial)
    try:
        with pytest.raises(screen.StopTrial):
            screen.before_request(req)
        assert trial.calls == []
    finally:
        screen.ACTIVE.reset(token)
