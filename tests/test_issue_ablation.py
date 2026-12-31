from types import SimpleNamespace

import httpx
import pytest

from app import net
from scripts import run_issue_ablation as study


def test_registered_factorial_sequence_and_isolation():
    rows = [item for worker in range(1, 5) for item in study.plan(worker)]
    ids = "T58 T92 T01 T91 T65 T53 T43 T29 T18 T47".split()
    order = ("baseline guide both check", "guide check baseline both",
             "check both guide baseline", "both baseline check guide")
    assert sorted(rows, key=lambda row: row[0]) == [
        (i, q, arm) for i, q in enumerate(ids, 1) for arm in order[(i - 1) % 4].split()
    ]
    expected = study.pilot.route("baseline")
    for arm, flags in zip(("baseline", "guide", "check", "both"), ("00", "10", "01", "11"), strict=True):
        assert study.route(arm) == dict(expected, CIVIL_QA_ISSUE_GUIDE=flags[0], CIVIL_QA_ISSUE_CHECK=flags[1])
    assert study.pilot.route("baseline") == expected
    with pytest.raises(ValueError):
        study.route("ranked")
    with pytest.raises(ValueError):
        list(study.plan(0))


@pytest.fixture
def work(monkeypatch, tmp_path):
    monkeypatch.setattr(study, "WORK", tmp_path)
    (tmp_path / "batch-1").mkdir()
    return tmp_path


def test_preflight_failure_pauses_all_workers_only_for_live_invocation(work):
    for active in (False, True):
        with pytest.raises(ValueError):
            with study.pause_on_failure(active):
                raise ValueError("simulated preflight drift")
        assert (work / "pause").exists() == active


@pytest.mark.parametrize("code", [401, 403, 404, 429])
def test_response_guard_blocks_retry_across_workers(work, code):
    request = SimpleNamespace(url=study.ENDPOINT + "/chat/completions", method="POST")
    with pytest.raises(RuntimeError, match="first"):
        study.require_start(2)
    study.before_request(request)
    study.after_response(1, SimpleNamespace(status_code=200))
    study.require_start(2)
    study.after_response(3, SimpleNamespace(status_code=code))
    assert (work / "pause").is_file()
    with pytest.raises(RuntimeError):
        study.before_request(request)
    with pytest.raises(RuntimeError):
        study.require_start(4)


@pytest.mark.parametrize("url,method", [(study.ENDPOINT + "/chat/completions", "GET"),
                                        (study.ENDPOINT + "/other", "POST")])
def test_unregistered_request_is_never_sent(work, url, method):
    with pytest.raises(RuntimeError):
        study.before_request(SimpleNamespace(method=method, url=url))
    assert (work / "pause").is_file()


def test_limited_response_prevents_next_transport_and_restores_factory(work, monkeypatch):
    calls = []

    def reply(request):
        calls.append(request.method)
        return httpx.Response(429)

    def mock_factory(timeout):
        return httpx.Client(transport=httpx.MockTransport(reply), timeout=timeout)

    monkeypatch.setattr(net, "new_client", mock_factory)
    target = study.ENDPOINT + "/chat/completions"
    with study.guard_requests(1):
        with net.new_client(1) as client:
            assert client.post(target).status_code == 429
        with net.new_client(1) as retry, pytest.raises(RuntimeError, match="paused"):
            retry.post(target)
    assert calls == ["POST"] and net.new_client is mock_factory
    assert not (work / "batch-1/http-200").exists()


def test_per_worker_consecutive_failures(work):
    assert study.check_calls(0, [None, 500]) == 1
    assert study.check_calls(1, [None, 200]) == 0
    assert study.check_calls(1, []) == 0  # blocked locally
    for codes in ([None], [500], None):
        with pytest.raises(RuntimeError):
            study.check_calls(1, codes)


def test_freeze_is_checked_even_before_first_request(work):
    settings = {"ids": ["A"], "app_sha": "frozen"}
    lock = work / "settings.json"
    with pytest.raises(FileNotFoundError):
        study.check_lock(settings, live=True)
    assert not lock.exists()
    lock.write_text('{"ids": ["A"], "app_sha": "frozen"}', encoding="utf8")
    study.check_lock(settings, live=True)
    with pytest.raises(RuntimeError, match="drift"):
        study.check_lock(dict(settings, app_sha="changed"), live=True)
    assert "frozen" in lock.read_text(encoding="utf8")
