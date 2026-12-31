# -*- coding: utf-8 -*-
"""`PUT /api/config` 的字段级白名单。

背景（2026-11-15）
------------------
页面要能切换模型与上下文窗口，所以 `llm` 段必须可写。但**不能整段放开**：

  - `llm.api_key` 若可写，一次 PUT 就能改掉运行中进程的密钥；
  - 虽然 `persist=True` 时会把 api_key 从落盘内容里剔除，但**内存态已经改了**；
  - 而且 `GET /config` 本来就不返回 api_key，前端无从得知原值，改了就是静默污染。

因此本文件守三条：
  1. `api_key` 写不进去，且**明确出现在 `rejected` 里**（不静默忽略）；
  2. `context_window` 超过该模型上限时 **400**，不落盘也不改内存；
  3. 其余既有段（loop/retrieval/verify）行为不变。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import admin as A


class _LLM:
    """用一个**实例**而不是类属性——类属性会被跨测试共享，导致
    `context_window` 被前一个用例改掉后污染后一个用例（2026-11-15 实测踩到）。"""

    def __init__(self) -> None:
        self.provider = "openai"
        self.api_style = "openai"
        self.base_url = "https://integrate.api.nvidia.com/v1"
        self.model = "nvidia/nemotron-3.5-bolt-e4b"
        self.api_key = "SERVER-SECRET-KEEP"
        self.temperature = 0.0
        self.top_p = 0.95
        self.context_window = 128000
        self.max_tokens = 4096
        self.max_tokens_cap = 32768
        self.timeout_s = 120.0


class _Loop:
    def __init__(self) -> None:
        self.max_turns = 8


class _Cfg:
    def __init__(self) -> None:
        self.llm = _LLM()
        self.loop = _Loop()


@pytest.fixture()
def cfg() -> _Cfg:
    return _Cfg()


@pytest.fixture()
def client(monkeypatch, cfg) -> TestClient:
    monkeypatch.setattr(A, "_cfg", lambda: cfg)
    # 审计与检索重置在本测试里不需要真实副作用
    monkeypatch.setattr(A, "auth_store", lambda: _NullAudit())
    app = FastAPI()
    app.include_router(A.router)

    @app.middleware("http")
    async def _fake_auth(request, call_next):
        request.state.user = {"id": 1, "username": "u", "role": "admin"}
        return await call_next(request)

    return TestClient(app)


class _NullAudit:
    def audit(self, *a, **k) -> None:
        return None


# ---------------------------------------------------------------- 不可写字段


def test_api_key_is_not_writable(client: TestClient, cfg) -> None:
    """核心安全断言：llm.api_key 不可写，且被显式拒绝。"""
    r = client.put("/api/config", json={"patch": {"llm.api_key": "ATTACKER-KEY"}, "persist": False})
    assert r.status_code == 200
    body = r.json()
    assert "llm.api_key" not in body["applied"]
    assert "llm.api_key" in body["rejected"], "被拒字段必须显式列出，不能静默忽略"
    # 内存里的原密钥没变
    assert cfg.llm.api_key == "SERVER-SECRET-KEEP"


def test_api_key_never_persisted(client: TestClient, monkeypatch, tmp_path) -> None:
    """即使 persist=True，落盘内容也不得含 api_key。

    persist 分支会调 `asdict(cfg)`，所以这里必须用**真的 Config dataclass**
    而不是假对象——否则测的是「asdict 会炸」而不是「api_key 不落盘」。
    """
    from app.config import LLMConfig, load_config

    real = load_config()
    real.llm = LLMConfig(api_key="SERVER-SECRET-KEEP", model="nvidia/nemotron-3.5-bolt-e4b")
    monkeypatch.setattr(A, "_cfg", lambda: real)

    captured: dict = {}

    def fake_write(self, text, encoding=None):
        captured["text"] = text

    monkeypatch.setattr("pathlib.Path.write_text", fake_write)
    r = client.put("/api/config", json={"patch": {"llm.model": "nvidia/nemotron-3.5-super-vl-120b-a12b"}, "persist": True})
    assert r.status_code == 200, r.text
    assert "nvidia/nemotron-3.5-super-vl-120b-a12b" in captured["text"]
    assert "SERVER-SECRET-KEEP" not in captured.get("text", ""), "api_key 泄漏到 config.yaml"


def test_unknown_section_rejected(client: TestClient) -> None:
    r = client.put("/api/config", json={"patch": {"auth.bootstrap_password": "x"}, "persist": False})
    assert r.status_code == 200
    assert "auth.bootstrap_password" in r.json()["rejected"]


# ---------------------------------------------------------------- 可写字段


def test_model_switch_is_allowed(client: TestClient, cfg) -> None:
    cfg.llm.api_key = ""
    url = "https://generativelanguage.googleapis.com/v1beta"
    r = client.put("/api/config", json={
        "patch": {"llm.model": "gemini-4-hydrogen", "llm.api_style": "gemini", "llm.base_url": url},
        "persist": False,
    })
    assert r.status_code == 200
    applied = r.json()["applied"]
    assert applied["llm.model"] == "gemini-4-hydrogen"
    assert applied["llm.api_style"] == "gemini"
    assert applied["llm.base_url"] == url


@pytest.mark.parametrize("changes", [
    {"llm.model": "gemini-4-hydrogen"},
    {"llm.api_style": "gemini"},
    {"llm.model": "gemini-4-hydrogen", "llm.api_style": "gemini"},
    {"llm.base_url": "https://generativelanguage.googleapis.com/v1beta", "llm.api_style": "gemini"},
])
def test_partial_cross_provider_changes_never_carry_a_service_key(client, cfg, changes):
    before = vars(cfg.llm).copy()
    response = client.put("/api/config", json={"patch": changes})
    assert response.status_code in (400, 403)
    assert before == vars(cfg.llm)
    assert "SERVER-SECRET-KEEP" not in response.text


def test_context_window_within_cap_allowed(client: TestClient) -> None:
    r = client.put("/api/config", json={"patch": {"llm.context_window": 64000}, "persist": False})
    assert r.status_code == 200
    assert r.json()["applied"]["llm.context_window"] == 64000


def test_model_endpoint_change_with_bound_key_is_rejected_before_any_change(client, cfg):
    before = vars(cfg.llm).copy()
    r = client.put("/api/config", json={"patch": {"llm.model": "trial", "llm.base_url": "https://example.org/v1"}})
    assert r.status_code in (400, 403) and "SERVER-SECRET-KEEP" not in r.text
    assert vars(cfg.llm) == before


def test_model_permission_is_required_for_endpoint_writes(client, cfg, monkeypatch):
    monkeypatch.setattr(A, "permissions_of", lambda _: {"admin.config.write"})
    r = client.put("/api/config", json={"patch": {"llm.model": "trial"}})
    assert r.status_code == 403 and cfg.llm.model != "trial"


def test_context_window_over_cap_is_400(client: TestClient, cfg) -> None:
    """超上限必须 400，且不得改动内存值。"""
    r = client.put("/api/config", json={"patch": {"llm.context_window": 999_999}, "persist": False})
    assert r.status_code == 400
    assert "上限" in r.text
    assert cfg.llm.context_window == 128000


def test_legacy_sections_still_work(client: TestClient) -> None:
    r = client.put("/api/config", json={"patch": {"loop.max_turns": 12}, "persist": False})
    assert r.status_code == 200
    assert r.json()["applied"]["loop.max_turns"] == 12


def test_response_always_has_rejected_key(client: TestClient) -> None:
    r = client.put("/api/config", json={"patch": {}, "persist": False})
    assert r.status_code == 200
    assert "rejected" in r.json()
