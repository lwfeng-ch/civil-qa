"""优化版入口必须先在隔离配置中完成本地试查，再把控制权交给启动器。"""
import os
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import app.api
from scripts import start_optimized as launch


@pytest.fixture
def demo(tmp_path, monkeypatch):
    work = tmp_path / "demo"
    web = tmp_path / "index.html"
    web.touch()
    monkeypatch.setattr(launch, "WORK", work)
    monkeypatch.setattr(launch, "WEB", web)
    cfg = SimpleNamespace(
        corpus=SimpleNamespace(index_dir=launch.fair_profile.ASSETS / "index"),
        retrieval=SimpleNamespace(top_k=10),
        auth=SimpleNamespace(db_path=work / "AUTH.db"),
        observability=SimpleNamespace(db_path=work / "OBS.db"),
    )
    retriever = Mock(health=dict(vector_backend="onnx", rerank_backend="onnx",
                                 vector_active=True, rerank_active=True, degraded=False))
    hit = SimpleNamespace(features={"vector_rank": 1, "rerank": 0.5})
    record = dict(vector_active=True, rerank_attempted=True, rerank_active=True,
                  recall_layers=["bm25", "vector"], degraded=False)
    retriever.search_with_record.return_value = ([hit], record)
    coverage = dict(status="complete", complete_laws=24, covered_articles=3154)
    runtime = SimpleNamespace(cfg=lambda: cfg, retriever=lambda: retriever, corpus_coverage=lambda *_: coverage)
    monkeypatch.setattr(app.api, "runtime", runtime, raising=False)
    monkeypatch.setattr(launch.fair_profile, "check_config", Mock())
    monkeypatch.setattr(launch.start_platform, "main", Mock(return_value=0))
    monkeypatch.setattr(launch, "pin_demo_provider", Mock())
    with patch.dict(os.environ, {"CIVIL_QA_SESSIONS_DB": "shared.db"}):
        yield SimpleNamespace(cfg=cfg, retriever=retriever, record=record, hit=hit, coverage=coverage)


def test_check_runs_local_query_without_starting_platform(demo, capsys, monkeypatch):
    for name in ("CIVIL_QA_ISSUE_GUIDE", "CIVIL_QA_ISSUE_CHECK"):
        monkeypatch.setenv(name, "1")
    with patch("socket.socket.connect", side_effect=AssertionError("network blocked")) as connect:
        assert launch.main(["--check"]) == 0
        connect.assert_not_called()
    launch.fair_profile.check_config.assert_called_once_with(demo.cfg)
    demo.retriever.search_with_record.assert_called_once()
    launch.start_platform.main.assert_not_called()
    assert os.environ["CIVIL_QA_OBS"] == "0"
    assert os.environ["CIVIL_QA_ISSUE_GUIDE"] == os.environ["CIVIL_QA_ISSUE_CHECK"] == "0"
    assert "3154" in capsys.readouterr().out


def test_start_is_loopback_only_with_isolated_storage(demo, monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "3")
    assert launch.main(["--port", "8081"]) == 0
    assert os.environ["WEB_CONCURRENCY"] == "1"
    assert os.environ["CIVIL_QA_FOCUSED"] == "0"
    launch.pin_demo_provider.assert_called_once_with()
    launch.start_platform.main.assert_called_once_with(["--host", "127.0.0.1", "--port", "8081"])
    assert os.environ["CIVIL_QA_LOCAL_DEMO"] == "1"
    assert os.environ["CIVIL_QA_TRACE_DIR"] == str(launch.WORK / "traces")
    for name in ("AUTH", "SESSIONS", "OBS", "GUARD", "EVAL"):
        assert os.environ[f"CIVIL_QA_{name}_DB"] == str(launch.WORK / f"{name}.db")


def test_focused_demo_keeps_history_isolated(demo):
    os.environ["CIVIL_QA_EVENT_YEARS"] = "1"
    work = launch.WORK.with_name(launch.WORK.name + "-focused")
    demo.cfg.auth.db_path = work / "AUTH.db"
    demo.cfg.observability.db_path = work / "OBS.db"
    assert launch.main(["--focused", "--check"]) == 0
    assert os.environ["CIVIL_QA_FOCUSED"] == "1"
    assert os.environ["CIVIL_QA_EVENT_YEARS"] == "0"
    assert all(os.environ[k] == "0" for k in ("CIVIL_QA_REF_BUDGET","CIVIL_QA_FINAL_BACKFILL","CIVIL_QA_DOMAIN_ROUTE"))
    assert os.environ["CIVIL_QA_TRACE_DIR"] == str(work / "traces")


def test_fourth_demo_isolated(demo):
    work = launch.WORK.with_name(launch.WORK.name + "-focused-years-grounded")
    demo.cfg.auth.db_path = work / "AUTH.db"
    demo.cfg.observability.db_path = work / "OBS.db"
    assert launch.main(["--grounded","--check"]) == 0
    assert all(os.environ["CIVIL_QA_"+key] == "1" for key in ("GROUNDED","FOCUSED","EVENT_YEARS"))
    assert os.environ["CIVIL_QA_TRACE_DIR"] == str(work / "traces")


@pytest.mark.parametrize(("option", "suffix"), [
    ("--issue-review", ""), ("--issue-paragraph", "-paragraph"), ("--issue-mixed", "-paragraph-mixed"),
])
def test_issue_review_activates_both_factors_and_uses_separate_history(demo, option, suffix):
    work = launch.WORK.with_name(launch.WORK.name + "-focused-years-grounded-issue-review" + suffix)
    demo.cfg.auth.db_path = work / "AUTH.db"
    demo.cfg.observability.db_path = work / "OBS.db"
    with patch("socket.socket.connect", side_effect=AssertionError("network blocked")) as connect:
        assert launch.main([option, "--check"]) == 0
        connect.assert_not_called()
    assert all(os.environ["CIVIL_QA_" + k] == "1" for k in ("FOCUSED", "GROUNDED", "ISSUE_GUIDE", "ISSUE_CHECK"))
    assert os.environ["CIVIL_QA_ISSUE_PARAGRAPH"] == str(int(bool(suffix)))
    assert os.environ["CIVIL_QA_ISSUE_MIXED"] == str(int(option == "--issue-mixed"))
    assert os.environ["CIVIL_QA_TRACE_DIR"] == str(work / "traces")
    launch.start_platform.main.assert_not_called()


def test_event_years_use_separate_storage_and_require_focused(demo):
    with pytest.raises(SystemExit):
        launch.main(["--event-years", "--check"])
    work = launch.WORK.with_name(launch.WORK.name + "-focused-years")
    demo.cfg.auth.db_path = work / "AUTH.db"
    demo.cfg.observability.db_path = work / "OBS.db"
    assert launch.main(["--focused", "--event-years", "--check"]) == 0
    assert os.environ["CIVIL_QA_FOCUSED"] == "1"
    assert os.environ["CIVIL_QA_EVENT_YEARS"] == "1"
    assert os.environ["CIVIL_QA_TRACE_DIR"] == str(work / "traces")


@pytest.mark.parametrize("args", [["--host", "0.0.0.0"], ["--port", "65536"], ["--port", "0"], ["--ingest"]])
def test_unsupported_options_cannot_reach_platform(demo, args):
    with pytest.raises(SystemExit) as e:
        launch.main(args)
    assert e.value.code == 2
    launch.start_platform.main.assert_not_called()


@pytest.mark.parametrize("failure", ["backend", "inactive", "corpus", "index", "storage", "web"])
def test_reject_bad_setup_before_query(demo, failure, tmp_path):
    if failure == "backend":
        demo.retriever.health["rerank_backend"] = "remote"
    elif failure == "inactive":
        demo.retriever.health["vector_active"] = False
    elif failure == "corpus":
        demo.coverage["status"] = "incomplete"
    elif failure == "index":
        demo.cfg.corpus.index_dir = tmp_path / "shared"
    elif failure == "storage":
        demo.cfg.auth.db_path = tmp_path / "shared.db"
    else:
        launch.WEB.unlink()
    assert launch.main([]) == 2
    demo.retriever.search_with_record.assert_not_called()
    launch.start_platform.main.assert_not_called()


@pytest.mark.parametrize("failure", ["degraded", "rerank_attempted", "vector_rank", "rerank", "recall_layers"])
def test_reject_query_without_actual_vector_or_rerank_use(demo, failure):
    if failure in demo.hit.features:
        del demo.hit.features[failure]
    elif failure == "recall_layers":
        demo.record[failure] = ["bm25"]
    else:
        demo.record[failure] = not demo.record[failure]
    assert launch.main([]) == 2
    launch.start_platform.main.assert_not_called()


def test_config_failure_hides_raw_errors(demo, capsys):
    launch.fair_profile.check_config.side_effect = RuntimeError("mock-private-value")
    assert launch.main(["--check"]) == 2
    output = capsys.readouterr()
    assert "NVIDIA_API_KEY" in output.err
    assert "mock-private-value" not in output.out + output.err
    demo.retriever.search_with_record.assert_not_called()
    launch.start_platform.main.assert_not_called()


def test_google_requires_own_credential(demo, monkeypatch, capsys):
    monkeypatch.setattr(launch, "dotenv_values", lambda *a, **kw: {})
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("CIVIL_QA_API_KEY", "unrelated")
    assert launch.main(["--google"]) == 2
    assert "GEMINI_API_KEY" in capsys.readouterr().err
    launch.start_platform.main.assert_not_called()


@pytest.mark.parametrize(("alias", "model"), [
    ("super", "nvidia/nemotron-3.5-super-vl-120b-a12b"),
    ("ultra", "nvidia/nemotron-3-ultra-550b-a55b"),
    ("lightning", "nvidia/nemotron-3.5-lightning-30b-a3b"),
])
def test_trial_model_selection_is_official_and_isolated(demo, monkeypatch, alias, model, capsys):
    monkeypatch.setenv("NVIDIA_API_KEY", "mock-credential")
    work = launch.WORK.with_name(launch.WORK.name + "-nim-" + alias)
    demo.cfg.auth.db_path = work / "AUTH.db"
    demo.cfg.observability.db_path = work / "OBS.db"
    demo.cfg.llm = SimpleNamespace(model=model, base_url=launch.fair_profile.ENDPOINT, api_key="mock-credential",
                                   provider="openai", api_style="openai", disable_thinking=True)
    assert launch.main(["--nim", alias, "--check"]) == 0
    launch.start_platform.main.assert_not_called()
    assert os.environ["CIVIL_QA_MODEL"] == model
    assert os.environ["CIVIL_QA_SESSIONS_DB"] == str(work / "SESSIONS.db")
    assert model in capsys.readouterr().out
    demo.cfg.llm.base_url = "https://example.org"
    assert launch.main(["--nim", alias, "--check"]) == 2
    demo.cfg.llm.base_url = launch.fair_profile.ENDPOINT
    demo.cfg.llm.model = "other"
    assert launch.main(["--nim", alias, "--check"]) == 2
    demo.cfg.llm.model = model
    demo.cfg.llm.api_key = "incorrect-mock"
    assert launch.main(["--nim", alias]) == 2
    launch.start_platform.main.assert_not_called()


@pytest.mark.parametrize("args", [["--nim", "other"], ["--nim", "lightning", "--google"]])
def test_trial_model_alias_and_google_are_exclusive(demo, args):
    with pytest.raises(SystemExit):
        launch.main(args)
    launch.start_platform.main.assert_not_called()


@pytest.mark.parametrize("bad_endpoint", [False, True])
def test_google_isolated_and_pinned(demo, monkeypatch, capsys, bad_endpoint):
    mock_secret = "private-mock-secret"
    monkeypatch.setenv("GEMINI_API_KEY", mock_secret)
    monkeypatch.setenv("CIVIL_QA_API_KEY", "unrelated")
    google_work = launch.WORK.parent / "optimized-demo-google"
    demo.cfg.auth.db_path = google_work / "AUTH.db"
    demo.cfg.observability.db_path = google_work / "OBS.db"
    demo.cfg.llm = SimpleNamespace(
        model=launch.GOOGLE_MODEL, api_key=mock_secret, api_style="openai", provider="openai",
        base_url="https://example.org" if bad_endpoint else launch.GOOGLE_URL, disable_thinking=False,
    )
    assert launch.main(["--google"]) == (2 if bad_endpoint else 0)
    assert launch.start_platform.main.call_count == int(not bad_endpoint)
    assert os.environ["CIVIL_QA_API_KEY"] == mock_secret
    assert os.environ["CIVIL_QA_BASE_URL"] == launch.GOOGLE_URL
    assert os.environ["CIVIL_QA_SESSIONS_DB"] == str(google_work / "SESSIONS.db")
    output = capsys.readouterr()
    assert mock_secret not in output.out + output.err


def test_demo_keeps_provider_and_preserves_ordinary_questions():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    server = FastAPI()
    launch.pin_demo_provider(server)

    @server.post("/api/ask")
    def ask(body: dict):
        return body

    with TestClient(server) as client:
        assert client.put("/api/config", json={}).status_code == 403
        assert client.post("/api/models/test/", json={}).status_code == 403
        assert client.post("/api/ask", json={"overrides": {"llm.model": "other"}}).status_code == 403
        assert client.post("/api/ask", content=b"x").status_code == 400
        q = {"question": "合同期限", "overrides": {}}
        assert client.post("/api/ask", json=q).json() == q
