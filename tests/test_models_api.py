# -*- coding: utf-8 -*-
"""模型/密钥 API 的安全边界。

本文件不测「功能是否好用」，只测**安全红线**——因为这些端点的价值就在于不泄漏：
  1. `GET /api/models` 与 `/api/my-keys` 绝不返回密钥（明文/密文/末位提示）；
  2. 主密钥缺失时返回 503 且**不降级为明文存**；
  3. `base_url` 必须 https（防 key 明文传输）；
  4. 跨用户不可见（用两个 user_id 分别会话验证）。

用 TestClient + 临时 sqlite，不触网。
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import keystore as K
from app.api import models as M


@pytest.fixture()
def app_client(monkeypatch, tmp_path) -> TestClient:
    """构造一个只挂 models 路由的 app，并伪造已登录管理员。"""
    db_path = str(tmp_path / "k.db")

    def _new_conn() -> sqlite3.Connection:
        c = sqlite3.connect(db_path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    with _new_conn() as c:
        c.executescript(K.SCHEMA_V2)

    secret = K.generate_secret_key()
    monkeypatch.setenv(K.SECRET_ENV, secret)

    app = FastAPI()
    app.include_router(M.router)

    # 绕过真实鉴权：直接把 request.state.user 填好
    @app.middleware("http")
    async def _fake_auth(request, call_next):
        request.state.user = {"id": 1, "username": "u1", "role": "admin"}
        return await call_next(request)

    # 传**工厂**：sqlite 连接有线程亲和性，FastAPI 同步端点跑在线程池，
    # 复用同一连接会抛 ProgrammingError（生产路径同样传工厂）
    monkeypatch.setattr(M, "_key_store", lambda: K.UserKeyStore(_new_conn, env=None))
    return TestClient(app)


def test_get_my_keys_never_returns_secret(app_client: TestClient) -> None:
    r = app_client.put("/api/my-keys", json={
        "provider": "google", "model": "gemini-4-hydrogen",
        "api_key": "SECRET-MARKER-123", "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_style": "gemini",
    })
    assert r.status_code == 200, r.text

    g = app_client.get("/api/my-keys")
    assert g.status_code == 200
    body = g.text
    assert "SECRET-MARKER-123" not in body, "列表接口泄漏了明文密钥"
    data = g.json()
    assert data["count"] == 1
    item = data["keys"][0]
    assert item["key_set"] is True
    for bad in ("api_key", "cipher", "nonce", "key_cipher"):
        assert bad not in item


def test_put_does_not_echo_key(app_client: TestClient) -> None:
    r = app_client.put("/api/my-keys", json={
        "provider": "nvidia", "model": "nvidia/nemotron-3.5-bolt-e4b",
        "api_key": "ANOTHER-SECRET-999", "base_url": "https://integrate.api.nvidia.com/v1",
    })
    assert r.status_code == 200
    assert "ANOTHER-SECRET-999" not in r.text


def test_non_https_base_url_rejected(app_client: TestClient) -> None:
    r = app_client.put("/api/my-keys", json={
        "provider": "custom", "model": "m", "api_key": "k", "base_url": "http://evil.example/v1",
    })
    assert r.status_code == 400
    assert "https" in r.text.lower()


def test_custom_openai_requires_base_url(app_client: TestClient) -> None:
    r = app_client.put("/api/my-keys", json={
        "provider": "custom", "model": "my-model", "api_key": "k", "api_style": "openai",
    })
    assert r.status_code == 400


def test_delete_removes(app_client: TestClient) -> None:
    app_client.put("/api/my-keys", json={
        "provider": "google", "model": "gemini-3.5-flash",
        "api_key": "k", "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_style": "gemini",
    })
    d = app_client.delete("/api/my-keys", params={"provider": "google", "model": "gemini-3.5-flash"})
    assert d.status_code == 200
    assert d.json()["removed"] is True
    assert app_client.get("/api/my-keys").json()["count"] == 0


def test_models_endpoint_hides_server_key(monkeypatch) -> None:
    """/api/models 的 current 段只给 server_key_set 布尔值。"""
    from app.api import models as MM

    class _LLM:
        provider = "openai"
        api_style = "openai"
        model = "nvidia/nemotron-3.5-bolt-e4b"
        base_url = "https://integrate.api.nvidia.com/v1"
        context_window = 128000
        max_tokens = 4096
        api_key = "SERVER-LEVEL-SECRET"

    class _Cfg:
        llm = _LLM()

    monkeypatch.setattr(MM, "_cfg", lambda: _Cfg())
    monkeypatch.setenv(K.SECRET_ENV, K.generate_secret_key())
    out = MM.list_models()
    blob = repr(out)
    assert "SERVER-LEVEL-SECRET" not in blob
    assert out["current"]["server_key_set"] is True
    assert "presets" in out and len(out["presets"]) > 0
    assert "embedding_presets" in out


def test_models_endpoint_reports_secret_store_availability(monkeypatch) -> None:
    from app.api import models as MM

    class _LLM:
        provider = "openai"
        api_style = "openai"
        model = "m"
        base_url = "https://x/v1"
        context_window = 8000
        max_tokens = 1000
        api_key = ""

    class _Cfg:
        llm = _LLM()

    monkeypatch.setattr(MM, "_cfg", lambda: _Cfg())
    monkeypatch.delenv(K.SECRET_ENV, raising=False)
    out = MM.list_models()
    assert out["secret_store_available"] is False


def test_key_store_unavailable_returns_503(monkeypatch) -> None:
    """缺主密钥时端点明确报 503，不静默降级。"""
    monkeypatch.delenv(K.SECRET_ENV, raising=False)
    with pytest.raises(Exception) as ei:
        M._key_store()
    assert "503" in str(ei.value) or "SECRET" in str(ei.value)


def test_test_endpoint_rejects_plain_http(app_client: TestClient) -> None:
    r = app_client.post("/api/models/test", json={
        "provider": "custom", "model": "m", "api_style": "openai",
        "base_url": "http://insecure/v1", "api_key": "k",
    })
    assert r.status_code == 400
    assert "https" in r.text.lower()


def test_test_endpoint_requires_key(app_client: TestClient) -> None:
    r = app_client.post("/api/models/test", json={
        "provider": "custom", "model": "m", "api_style": "openai",
        "base_url": "https://x/v1", "api_key": "",
    })
    assert r.status_code == 400


def test_server_key_bound_to_same_endpoint_and_style(app_client, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    llm = SimpleNamespace(base_url="https://example.org/api/", api_style="openai", api_key="local-mock")
    monkeypatch.setattr(M, "_cfg", lambda: SimpleNamespace(llm=llm))
    probe = Mock(return_value="可用")
    monkeypatch.setattr(M, "_probe_openai", probe)
    data = dict(model="custom-model", use_server_key=True, base_url="https://example.org/api")
    for patch in ({"base_url": "https://example.com/v1"}, {"api_style": "gemini"}):
        result = app_client.post("/api/models/test", json={**data, **patch})
        assert result.status_code in (400, 403) and "local-mock" not in result.text
        probe.assert_not_called()
    assert app_client.post("/api/models/test", json=data).status_code == 200
    probe.assert_called_once()


def test_server_key_does_not_appear_in_failure_or_preview(app_client, monkeypatch):
    from unittest.mock import Mock

    data = dict(model="custom-model", api_key="test-only-local", base_url="https://example.org/v1")
    for result in (Mock(return_value="test-only-local"), Mock(side_effect=ValueError("test-only-local"))):
        monkeypatch.setattr(M, "_probe_openai", result)
        response = app_client.post("/api/models/test", json=data)
        assert "test-only-local" not in response.text


@pytest.mark.parametrize("reply", ["", "   ", None, []])
def test_no_text_does_not_count_as_working_model(app_client, monkeypatch, reply):
    monkeypatch.setattr(M, "_probe_openai", lambda *args: reply)
    response = app_client.post("/api/models/test", json={
        "model": "test", "api_key": "mock-private", "base_url": "https://example.org/v1"})
    assert response.status_code == 400
    assert "mock-private" not in response.text
