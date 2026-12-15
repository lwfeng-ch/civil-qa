# -*- coding: utf-8 -*-
"""运行时可靠性守卫：墙钟 deadline 传递与配置/检索一致性。"""
from __future__ import annotations

import time

from app.config import load_config
from app.loop.driver import FakeDriver, OpenAIDriver, Runtime
from app.loop.evidence import EvidencePool
from app.loop.protocol import Decision


def _rt(deadline: float = 0.0) -> Runtime:
    return Runtime(question="q", evidence=EvidencePool(), deadline_ts=deadline)


def test_runtime_default_deadline_zero():
    assert Runtime(question="q", evidence=EvidencePool()).deadline_ts == 0.0


def test_openai_expired_deadline_short_circuits(monkeypatch):
    import app.net as net_mod

    def _boom(*a, **k):
        raise AssertionError("过期 deadline 不应建连")

    monkeypatch.setattr(net_mod, "new_client", _boom)
    drv = OpenAIDriver(base_url="https://example.invalid/v1", model="m", api_key="k")
    dec = drv.decide([{"role": "user", "content": "hi"}], _rt(time.time() - 1))
    assert dec.valid is False
    assert dec.transport_error is True
    assert "deadline" in dec.error


def test_openai_caps_timeout_to_remaining(monkeypatch):
    import app.net as net_mod

    seen = {}

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": '{"tool":"submit_plan","args":{"queries":["x"]}}'}}]}

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def post(self, url, headers, json=None):  # noqa: A002
            return _Resp()

    def _new_client(timeout, **kwargs):
        seen["timeout"] = timeout
        return _Client()

    monkeypatch.setattr(net_mod, "new_client", _new_client)
    drv = OpenAIDriver(
        base_url="https://example.invalid/v1", model="m", api_key="k", timeout_s=60.0, max_retries=1
    )
    dec = drv.decide([{"role": "user", "content": "hi"}], _rt(time.time() + 2.0))
    assert dec.valid is True
    assert 0.5 <= seen["timeout"] <= 2.0


def test_gemini_expired_deadline_short_circuits():
    from app.loop import gemini as G

    def _transport(payload):
        raise AssertionError("过期 deadline 不应发起请求")

    drv = G.GeminiDriver(base_url="https://x/v1beta", model="m", api_key="k", transport=_transport)
    dec = drv.decide([{"role": "user", "content": "hi"}], _rt(time.time() - 1))
    assert dec.valid is False and dec.transport_error is True
    assert "deadline" in dec.error


def test_fc_expired_deadline_short_circuits():
    from app.loop.fc import FCDriver

    class _Inner:
        base_url = "https://example.invalid/v1"
        model = "m"
        timeout_s = 60.0

        def decide(self, messages, runtime):
            raise AssertionError("过期 deadline 不应回退到 inner")

    def _transport(messages, tools):
        raise AssertionError("过期 deadline 不应发 FC 请求")

    drv = FCDriver(_Inner(), transport=_transport)
    dec = drv.decide([{"role": "user", "content": "hi"}], _rt(time.time() - 1))
    assert dec.valid is False and dec.transport_error is True
    assert "deadline" in dec.error


class _StubRetriever:
    def __init__(self, cfg):
        self.cfg = cfg


def test_make_engine_overrides_retrieval_not_ignored(monkeypatch):
    from app.api import runtime as R

    cfg = load_config()
    monkeypatch.setitem(R._state, "cfg", cfg)
    monkeypatch.setitem(R._state, "retriever", None)
    monkeypatch.setattr(R, "Retriever", _StubRetriever)

    shared = R.retriever()
    eng = R.make_engine("normal")
    assert eng.retriever is shared

    over = R.make_engine("normal", overrides={"retrieval.top_k": 7})
    assert over.retriever is not shared
    assert over.retriever.cfg.retrieval.top_k == 7
    # 共享检索器保持原配置，未被单请求 override 污染
    assert shared.cfg.retrieval.top_k == cfg.retrieval.top_k


def test_engine_passes_deadline_to_driver():
    from app.loop.engine import Engine

    class _NoIndexRetriever:
        pass

    cfg = load_config()
    cfg.loop.wall_time_s = 30
    inner = FakeDriver(mode="smalltalk")
    seen: list[float] = []

    class _Spy:
        def decide(self, messages, runtime):
            seen.append(runtime.deadline_ts)
            return inner.decide(messages, runtime)

    t0 = time.time()
    res = Engine(cfg, retriever=_NoIndexRetriever(), driver=_Spy()).run(
        "你好", trace_dir="tests/_tmp/traces", trace_source="test"
    )
    assert res.status == "passed"
    assert seen, "driver.decide 必须被调用"
    assert t0 + 30 <= seen[0] <= time.time() + 30.5


def test_engine_transport_backoff_respects_wall_time():
    from app.loop.engine import Engine

    class _NoIndexRetriever:
        pass

    class _SlowTransportDriver:
        def __init__(self):
            self.calls = 0

        def decide(self, messages, runtime):
            self.calls += 1
            time.sleep(0.6)
            return Decision("", {}, "", valid=False, error="HTTP 429", transport_error=True)

    cfg = load_config()
    cfg.loop.wall_time_s = 0.5
    drv = _SlowTransportDriver()
    res = Engine(cfg, retriever=_NoIndexRetriever(), driver=drv).run(
        "房东不退押金怎么办？", trace_dir="tests/_tmp/traces", trace_source="test"
    )
    assert drv.calls == 1
    assert res.status == "degraded"
    assert res.gate == "wall_time"
