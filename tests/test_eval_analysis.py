import json

import pytest

from tests.test_eval_jobs import BASE, launch
from tests.test_eval_jobs import bench as workbench_fixture

bench = workbench_fixture


def test_analysis_credential_binding_and_permissions(bench, monkeypatch):
    from app.api import runtime
    from app.auth.deps import auth_store
    from app.eval_analysis import check_service
    from app.eval_store import Problem
    from copy import deepcopy

    client, _ = bench
    bad = deepcopy(runtime.cfg())
    bad.llm.provider = "openai"
    bad.llm.base_url = "https://unbound.example/v1"
    with pytest.raises(Problem):
        check_service(bad)
    monkeypatch.setattr(auth_store(), "resolve_session_with_idle", lambda *a, **k: {"id": 123, "role": "reviewer"})
    monkeypatch.setattr(auth_store(), "role_permissions", lambda role: {"admin.eval", "admin.models"})
    assert not client.get(BASE + "/analysis/options").json()["can_use_personal"]
    payload = {"source": "personal", "model": "m", "provider": "custom", "binding_version": "a"}
    assert client.post(BASE + "/analysis/test", json=payload).status_code == 403
    assert client.post(BASE + "/analysis/keys", json={"selection": payload}).status_code == 403


@pytest.mark.parametrize("bound", [False, True])
def test_nvidia_default_is_independent_of_other_trusted_service(bench, monkeypatch, bound):
    from app import eval_analysis as analysis
    from app.api import runtime
    from app.loop.providers import NVIDIA_BASE

    client, _ = bench
    llm = runtime.cfg().llm
    other = dict(provider="openai", model="other", api_style="openai", base_url="https://other.example/v1")
    for field, value in other.items():
        monkeypatch.setattr(llm, field, value)
        monkeypatch.setitem(analysis.DEPLOYMENT, field.upper(), value)
    monkeypatch.setenv("CIVIL_QA_API_KEY", "other-fixture")
    monkeypatch.setattr(llm, "api_key", "cached-fixture")
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    if bound:
        monkeypatch.setenv("NVIDIA_API_KEY", "nvidia-fixture")
    monkeypatch.setattr(analysis, "public_address", lambda _: "192.0.2.1")
    sent = []

    def send(target, prompt):
        sent.append((target["base_url"], target["model"], target["api_key"]))
        return "OK"

    monkeypatch.setattr(analysis, "send", send)
    catalog = client.get(BASE + "/analysis/options").json()
    services = [c for c in catalog["choices"] if c["source"] == "service"]
    default = catalog["default"]
    assert default["model"] == analysis.DEFAULT_MODEL and default["base_url"] == NVIDIA_BASE
    assert services[0] == default and default["key_set"] is bound
    assert len(services) == 2 and services[1]["model"] == "other"
    assert "fixture" not in str(catalog)

    def probe(choice):
        return client.post(BASE + "/analysis/test", json=dict(source="service", binding_version=choice["binding_version"]))

    assert probe(services[1]).is_success
    monkeypatch.setattr(llm, "base_url", "https://changed.example/v1")
    assert probe(services[1]).status_code == 409
    response = probe(default)
    assert response.status_code == (200 if bound else 409)
    if not bound:
        assert "unbound_service" in response.text
    expected = [(other["base_url"], "other", "other-fixture")]
    if bound:
        expected.append((NVIDIA_BASE, analysis.DEFAULT_MODEL, "nvidia-fixture"))
    assert sent == expected
    assert llm.api_key == "cached-fixture"


def test_personal_target_version_and_audit(bench, monkeypatch):
    from app.auth import keystore
    from app import eval_analysis
    from app.auth.deps import auth_store

    client, _ = bench
    monkeypatch.setenv(keystore.SECRET_ENV, keystore.generate_secret_key())
    monkeypatch.setattr(eval_analysis, "public_address", lambda *_: "8.8.8.8")
    audited = []
    monkeypatch.setattr(auth_store(), "audit", lambda *a, **kw: audited.append((a, kw)))
    selection = dict(
        source="custom",
        model="sample-" + str(id(client)),
        base_url="https://one.example/v1",
        api_key="private-key-fixture",
    )
    payload = {"selection": selection, "expected_version": None, "confirm_replace": False}
    key = client.post(BASE + "/analysis/keys", json=payload)
    assert key.is_success and "private-key-fixture" not in key.text
    old = key.json()["binding_version"]
    selection["base_url"] = "https://two.example/v1"
    assert client.post(BASE + "/analysis/keys", json=payload).status_code == 409
    payload.update(confirm_replace=True, expected_version=old)
    assert client.post(BASE + "/analysis/keys", json=payload).is_success
    previous = dict(source="personal", provider="custom", model=selection["model"], binding_version=old)
    assert client.post(BASE + "/analysis/test", json=previous).status_code == 409
    assert "config.user_key.upsert" in str(audited) and "private-key-fixture" not in str(audited)


def test_analysis_first_twenty_and_failure_preserves_report(bench, monkeypatch):
    from app import eval_analysis

    client, service = bench
    path = BASE + "/runs/" + launch(client).json()["id"]
    service.thread.join(5)
    real = client.get(path + "/report?variant=base").json()["markdown"]
    items = [dict(id=str(i), question="Q" * 500, answer="A" * 600, ok=False, status="error") for i in range(21)]
    samples = eval_analysis.samples(items)
    assert len(samples) == 20 and len(samples[0]["question"]) == 200 and len(samples[0]["answer"]) == 400
    assert eval_analysis.samples([]) == []
    monkeypatch.setattr(eval_analysis, "public_address", lambda *_: "8.8.8.8")
    key = "sensitive-fixture-only"
    payload = {"selection": dict(source="custom", model="demo", base_url="https://test.example/v1", api_key=key)}
    content = json.dumps(dict(conclusion="结论", losses="失分", suggestions="建议"))
    monkeypatch.setattr(eval_analysis, "send", lambda *a, **k: content)
    successful = client.post(path + "/analysis", json=payload)
    assert successful.is_success and key not in successful.text
    full = client.get(path + "/download?variant=full").text
    assert "失分" in full and full != real
    assert client.get(path + "/download?variant=base").text == real
    monkeypatch.setattr(eval_analysis, "send", lambda *a, **k: key)
    failure = client.post(path + "/analysis", json=payload)
    assert failure.status_code == 502 and key not in failure.text
    assert client.get(path + "/download?variant=base").text == real
    assert client.get(path + "/download").text == client.get(path + "/download?variant=full").text == full
    payload["selection"]["base_url"] = "http://bad.example"
    assert client.post(path + "/analysis", json=payload).status_code == 400


@pytest.mark.parametrize("variant", ["base", "full"])
@pytest.mark.parametrize("committed", [False, True])
def test_report_commit_failure_reclaims_only_unreferenced_publication(bench, monkeypatch, variant, committed):
    from contextlib import contextmanager
    from app import eval_analysis

    client, service = bench
    store = service.store
    db = store.db
    monkeypatch.setattr(eval_analysis, "public_address", lambda _: "192.0.2.1")
    payload = dict(selection=dict(source="custom", model="m", base_url="https://test.example/v1", api_key="local-only"))
    text = "first"
    monkeypatch.setattr(eval_analysis, "send", lambda *_: json.dumps(dict(conclusion=text, losses="x", suggestions="y")))
    if variant == "full":
        path = BASE + "/runs/" + launch(client).json()["id"]
        service.thread.join(5)
        assert client.post(path + "/analysis", json=payload).is_success
        text = "second"
    before = {p: p.read_bytes() for p in store.report_root.rglob("*.md")}
    faults = []

    @contextmanager
    def fail_commit(write=False):
        with db(write) as conn:
            yield conn
            files = set(store.report_root.rglob("*.md")) - before.keys()
            if write and files and not faults:
                faults.append(files.pop())
                if committed:
                    conn.commit()
                raise OSError("commit acknowledgement lost")

    with monkeypatch.context() as patch:
        patch.setattr(store, "db", fail_commit)
        if variant == "full":
            client.post(path + "/analysis", json=payload)
        else:
            path = BASE + "/runs/" + launch(client).json()["id"]
            service.thread.join(5)
    assert len(faults) == 1 and faults[0].exists() == committed
    assert all(p.read_bytes() == content for p, content in before.items())
    if variant == "full":
        full = client.get(path + "/download").text
        assert ("second" if committed else "first") in full
        assert "second" not in client.get(path + "/download?variant=base").text
    else:
        run = client.get(path).json()["run"]
        assert run["status"] == ("completed" if committed else "interrupted")
        assert run["done"] == run["total"]
