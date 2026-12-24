import threading
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

BASE = "/api/eval"


def answer(question, **kwargs):
    kwargs["on_event"]({"event": "intent", "seq": 1, "ts": 0, "raw_head": "private"})
    return SimpleNamespace(
        answer="已回答", status="passed", rounds=1, tokens=20, elapsed_s=0.2, citations=[], checks=[]
    )


@pytest.fixture
def bench(tmp_path, monkeypatch, admin_client):
    from app.api import evaluation
    from app import eval_worker

    monkeypatch.setenv("CIVIL_QA_EVAL_DB", str(tmp_path / "eval.db"))
    monkeypatch.setattr(eval_worker, "Retriever", lambda config: object())
    monkeypatch.setattr(eval_worker, "Engine", lambda *a, **k: SimpleNamespace(run=answer))
    yield admin_client, evaluation.service()
    evaluation.shutdown()


def launch(client, source=None, request_id=None):
    source = source or client.get(BASE + "/sets").json()["items"][0]
    return client.post(
        BASE + "/runs",
        json={
            "request_id": request_id or str(uuid4()),
            "set_id": source["id"],
            "version": source["version"],
            "mode": "normal",
        },
    )


def test_offline_login_password_is_private_and_removed_on_exit(tmp_path, monkeypatch, capsys):
    import os
    import sys
    import uvicorn
    from tests import serve_eval_offline as offline

    monkeypatch.setattr(offline, "__file__", str(tmp_path / "serve_eval_offline.py"))
    monkeypatch.setattr(sys, "argv", ["offline"])
    monkeypatch.setattr(offline, "_offline_app", lambda root: (object(), "offline-test-value"))

    def run(*args, **kwargs):
        output = capsys.readouterr()
        assert "offline-test-value" not in output.out + output.err
        files = list(tmp_path.rglob("admin-password.txt"))
        assert len(files) == 1 and str(files[0]) in output.out
        assert files[0].read_text(encoding="utf-8").strip() == "offline-test-value"
        if os.name != "nt":
            assert files[0].stat().st_mode & 0o077 == 0
        raise KeyboardInterrupt

    monkeypatch.setattr(uvicorn, "run", run)
    with pytest.raises(KeyboardInterrupt):
        offline.main()
    assert not list(tmp_path.rglob("admin-password.txt"))


def test_eval_store_migration_and_owner_lock(tmp_path):
    from app.eval_store import Store, Problem

    path = tmp_path / "new.db"
    store = Store(path)
    try:
        with pytest.raises(Problem):
            Store(path)
        with store.db() as db:
            assert db.execute("pragma user_version").fetchone()[0] == 1
    finally:
        store.close()
    Store(path).close()


def test_eval_scope_matrix(admin_client, anon_client, monkeypatch, tmp_path):
    monkeypatch.setenv("CIVIL_QA_EVAL_DB", str(tmp_path / "eval.db"))
    assert anon_client.get(BASE + "/runs").status_code == 401
    from app.api import evaluation
    from app.auth.deps import auth_store
    from app import eval_worker

    monkeypatch.setattr(eval_worker, "Retriever", lambda config: object())
    monkeypatch.setattr(eval_worker, "Engine", lambda *a, **k: SimpleNamespace(run=answer))
    try:
        first = launch(admin_client).json()
        evaluation.service().thread.join(5)
        path = BASE + "/runs/" + first["id"]
        monkeypatch.setattr(auth_store(), "resolve_session_with_idle", lambda *a, **k: {"id": 888, "role": "admin"})
        assert admin_client.get(BASE + "/runs").json()["total"] == 0
        for suffix in ("", "/report", "/events", "/download", "/rows/1"):
            assert admin_client.get(path + suffix).status_code == 404
        for suffix in ("/resume", "/stop", "/analysis"):
            assert admin_client.post(path + suffix, json={"attempt": 1}).status_code == 404
        monkeypatch.setattr(auth_store(), "role_permissions", lambda role: frozenset())
        assert admin_client.get(BASE + "/sets").status_code == 403
    finally:
        evaluation.shutdown()


def test_offline_import_to_report(bench, tmp_path):
    client, service = bench
    body = (Path(__file__).parents[1] / "data/eval/case_testset_v1.csv").read_bytes()
    params = {"filename": "case.csv"}
    preview = client.post(BASE + "/sets/preview", params=params, content=body).json()
    assert preview["count"] == 100
    assert not list(tmp_path.rglob("*.jsonl"))
    response = client.post(
        BASE + "/sets", params=params, content=body, headers={"X-Eval-Preview": preview["preview_token"]}
    )
    assert response.status_code == 201
    source = response.json()
    new = launch(client, source)
    assert new.status_code == 202
    path = BASE + "/runs/" + new.json()["id"]
    service.thread.join(30)
    result = client.get(path).json()
    assert result["run"]["status"] == "completed"
    assert result["summary"]["n"] == len(result["rows"]) == 100
    assert len(client.get(path + "/rows/57").json()["turns"]) == 2
    assert client.delete(BASE + "/sets/" + source["id"]).is_success
    assert client.get(path + "/download?format=json").json()["summary"] == result["summary"]
    assert client.get(path + "/download").text == client.get(path + "/report").json()["markdown"]
    assert list(tmp_path.rglob("base.md"))


def pause_first(monkeypatch):
    from app import eval_worker

    started = threading.Event()
    release = threading.Event()

    def run(question, **kw):
        started.set()
        assert release.wait(8)
        return answer(question, **kw)

    monkeypatch.setattr(eval_worker, "Engine", lambda *a, **k: SimpleNamespace(run=run))
    return started, release


def test_start_race_sse_and_row_error(bench, monkeypatch):
    client, service = bench
    started, release = pause_first(monkeypatch)
    token = str(uuid4())
    try:
        run = launch(client, request_id=token).json()
        assert started.wait(4)
        assert launch(client).status_code == 409
        assert launch(client, request_id=token).json()["id"] == run["id"]
        assert "busy" in client.get(BASE + "/run").text
        assert client.get(BASE + "/runs").json()["busy"]
    finally:
        release.set()
        service.thread.join(5)


def test_eval_does_not_block_or_trip_ask(bench, monkeypatch):
    from app.api import runtime

    client, service = bench
    monkeypatch.setattr(runtime, "make_engine", lambda *_: pytest.fail("shared engine"))
    with runtime.run_lock:
        run = launch(client).json()
        service.thread.join(5)
        assert client.get(BASE + "/runs/" + run["id"]).json()["run"]["status"] == "completed"


def test_error_in_middle_commits_once_and_continues(bench, monkeypatch):
    from app import eval_worker

    client, service = bench
    calls = []

    def run(question, **kwargs):
        calls.append(question)
        if len(calls) == 2:
            raise TimeoutError("hidden")
        return answer(question, **kwargs)

    monkeypatch.setattr(eval_worker, "Engine", lambda *a, **k: SimpleNamespace(run=run))
    path = BASE + "/runs/" + launch(client).json()["id"]
    service.thread.join(5)
    data = client.get(path).json()
    assert data["run"]["status"] == "completed"
    assert data["summary"]["n"] == len(data["rows"]) == 12
    assert [r["position"] for r in data["rows"] if r["execution_failure"]] == [2]
    assert data["rows"][1]["status"] == "error" and data["rows"][-1]["status"] == "passed"
    assert "hidden" not in client.get(path + "/rows/2").text


def test_ask_completes_while_evaluation_breaker_is_open(bench, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from app import eval_worker, guard
    from app.api import runtime
    from app.guard.breaker import Breaker
    from app.loop.engine import Engine

    client, service = bench
    entered, release = threading.Event(), threading.Event()
    shared = SimpleNamespace(_rerank_down_until=0)
    monkeypatch.setitem(runtime._state, "retriever", shared)
    monkeypatch.setattr(guard, "_breaker", Breaker(1))
    monkeypatch.setattr(runtime.cfg().guard, "enabled", True)
    monkeypatch.setattr(runtime.cfg().guard, "breaker_failures", 1)
    monkeypatch.setattr(eval_worker, "Retriever", lambda cfg: SimpleNamespace(_rerank_down_until=0))
    monkeypatch.setattr(eval_worker, "Engine", Engine)
    private = []

    def run(self, question, **kwargs):
        if kwargs.get("trace_kind") == "eval":
            if not private:
                self.driver.breaker.record(False)
                self.retriever._rerank_down_until = 100
                private.append((self.driver.breaker, self.retriever))
                entered.set()
                assert release.wait(8)
            return answer(question, **kwargs)
        self.driver.breaker.before()
        return SimpleNamespace(to_dict=lambda: dict(state=self.driver.breaker.state, cooldown=self.retriever._rerank_down_until))

    monkeypatch.setattr(Engine, "run", run)
    source = client.get(BASE + "/sets").json()["items"][0]
    launched = client.post(BASE + "/runs", json=dict(request_id=str(uuid4()), set_id=source["id"], version=source["version"], mode="auto"))
    assert launched.status_code == 202
    with ThreadPoolExecutor(1) as pool:
        try:
            assert entered.wait(4)
            response = pool.submit(client.post, "/api/ask", json={"question": "租房押金能否退还？"}).result(4)
            assert response.status_code == 200 and response.json() == {"state": "closed", "cooldown": 0}
            assert private[0][0].state == "open" and private[0][1]._rerank_down_until == 100
            assert service.thread.is_alive()
        finally:
            release.set()
            service.thread.join(5)
    assert client.get(BASE + "/runs/" + launched.json()["id"]).json()["run"]["status"] == "completed"


@pytest.mark.parametrize("mode", ["auto", ""])
def test_legacy_driver_uses_checked_binding_and_stops_on_drift(bench, monkeypatch, mode):
    from app.api import runtime
    from app.eval_analysis import DEFAULT_MODEL
    from app.loop.engine import Engine
    from app.loop.providers import NVIDIA_BASE

    client, _ = bench
    cfg = runtime.cfg()
    monkeypatch.setitem(runtime._state, "retriever", object())
    monkeypatch.setattr(cfg.guard, "enabled", False)
    monkeypatch.setattr(cfg.llm, "provider", "openai")
    monkeypatch.setattr(cfg.llm, "base_url", NVIDIA_BASE)
    monkeypatch.setattr(cfg.llm, "model", DEFAULT_MODEL)
    monkeypatch.setattr(cfg.llm, "api_style", "openai")
    monkeypatch.setattr(cfg.llm, "api_key", "stale-fixture")
    monkeypatch.delenv("CIVIL_QA_API_KEY", raising=False)
    monkeypatch.setenv("NVIDIA_API_KEY", "checked-fixture")
    seen = []

    def run(self, question, **kwargs):
        seen.append((self.driver.base_url, self.driver.model, self.driver.api_key))
        cfg.llm.base_url = "https://changed.example/v1"
        return answer(question, on_event=lambda _: None)

    monkeypatch.setattr(Engine, "run", run)
    stream = client.get(BASE + "/run", params={"mode": mode}).text
    assert seen == [(NVIDIA_BASE, DEFAULT_MODEL, "checked-fixture")]
    assert '"type": "error"' in stream and "fixture" not in stream
    assert cfg.llm.api_key == "stale-fixture"


@pytest.mark.parametrize("spawn_failure", [False, True])
def test_storage_failure_blocks_admission_until_interrupt_commits(bench, monkeypatch, spawn_failure):
    from app import eval_worker

    client, service = bench
    interrupt = service._interrupt
    failed = threading.Event()

    def unavailable(*args):
        failed.set()
        raise OSError("storage")

    def fail_spawn(thread):
        if thread.name == "evaluation":
            raise RuntimeError("spawn")
        start(thread)

    with monkeypatch.context() as patch:
        patch.setattr(service, "_interrupt", unavailable)
        if spawn_failure:
            start = threading.Thread.start
            patch.setattr(threading.Thread, "start", fail_spawn)
        else:
            patch.setattr(service.store, "publish_report", unavailable)
        response = launch(client)
        if spawn_failure:
            assert response.status_code == 503
        else:
            service.thread.join(5)
        assert failed.is_set() and eval_worker.EVAL_LOCK.locked()
        assert launch(client).status_code in (409, 503)
        assert "busy" in client.get(BASE + "/run").text

    def checked_interrupt(*args):
        assert eval_worker.EVAL_LOCK.locked()
        interrupt(*args)

    monkeypatch.setattr(service, "_interrupt", checked_interrupt)
    history = client.get(BASE + "/runs").json()
    assert not history["busy"] and len(history["items"]) == 1
    run = history["items"][0]
    assert run["status"] == "interrupted" and run["current"] is None
    path = BASE + "/runs/" + run["id"]
    assert client.post(path + "/resume", json={"attempt": 1}).status_code == 202
    service.thread.join(5)
    result = client.get(path).json()
    assert result["run"]["status"] == "completed" and len(result["rows"]) == 12


def test_stop_restart_resume_once(bench, monkeypatch):
    client, service = bench
    started, release = pause_first(monkeypatch)
    path = BASE + "/runs/" + launch(client).json()["id"]
    try:
        assert started.wait(4)
        assert client.post(path + "/stop", json={"attempt": 1}).status_code == 202
    finally:
        release.set()
        service.thread.join(5)
    assert client.get(path).json()["run"]["done"] == 1
    assert client.post(path + "/resume", json={"attempt": 1}).is_success
    service.thread.join(5)
    assert client.post(path + "/resume", json={"attempt": 1}).status_code == 409
    rows = client.get(path).json()["rows"]
    assert len(rows) == len({r["id"] for r in rows}) == 12


def test_shutdown_checkpoint_handoff(bench, monkeypatch):
    from app.api import evaluation

    client, service = bench
    started, release = pause_first(monkeypatch)
    path = BASE + "/runs/" + launch(client).json()["id"]
    assert started.wait(4)
    closer = threading.Thread(target=evaluation.shutdown)
    closer.start()
    assert service.closing.wait(4)
    release.set()
    closer.join(6)
    run = client.get(path).json()["run"]
    assert run["status"] == "interrupted" and run["done"] == 1


def test_sse_replays_committed_rows(bench):
    client, service = bench
    path = BASE + "/runs/" + launch(client).json()["id"]
    service.thread.join(5)
    stream = client.get(path + "/events", headers={"Last-Event-ID": "10"}).text
    assert stream.count("event: row") == 2 and "event: end" in stream
    assert "id: 11" in stream and "id: 12" in stream
    run = client.get(BASE + "/runs").json()["items"][0]
    assert run["completion_rate"] == 1 and run["completion_rate_denominator"] == 12


def test_resume_report_only_after_profile_change(bench, monkeypatch):
    from app import eval_worker

    client, service = bench
    with monkeypatch.context() as patch:
        patch.setattr(service.store, "publish_report", lambda *a, **kw: (_ for _ in ()).throw(OSError()))
        path = BASE + "/runs/" + launch(client).json()["id"]
        service.thread.join(5)
    before = client.get(path).json()
    assert before["run"]["status"] == "interrupted" and len(before["rows"]) == 12
    monkeypatch.setattr(eval_worker, "execution_config", lambda *_: pytest.fail("should only render"))
    assert client.post(path + "/resume", json={"attempt": 1}).status_code == 202
    service.thread.join(5)
    after = client.get(path).json()
    assert after["run"]["status"] == "completed" and before["rows"] == after["rows"]


def test_reports_distinct_safe_and_recoverable(bench, tmp_path):
    client, service = bench
    for _ in range(2):
        path = BASE + "/runs/" + launch(client).json()["id"]
        service.thread.join(5)
    assert len(list(tmp_path.rglob("base.md"))) == 2
    result = client.get(path + "/download")
    assert "attachment" in result.headers["content-disposition"]
    assert client.get(path + "/download?format=../private").status_code >= 400
    for f in tmp_path.rglob("base.md"):
        f.unlink()
    assert client.get(path + "/download").text == result.text
    assert len(list(tmp_path.rglob("base.md"))) == 1
