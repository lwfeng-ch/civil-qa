"""观测层契约测试（全部离线，不产生任何真实模型调用）。

锁住五件事：
  1. 建表幂等，trace/span/event 三层能正确落库并读回；
  2. 密钥类字段被脱敏，且 `max_tokens` 这类正常参数不被误伤；
  3. 超长请求体按上限截断并置 truncated 标记；
  4. embedding 的 4096 维向量只存摘要（否则单次调用就写数 MB）；
  5. 没有活跃 trace 时，外部调用自建独立 trace —— 「所有外部调用都有记录」不依赖调用方。
"""
from __future__ import annotations

import json

import pytest

from app.observe import (
    configure,
    disable,
    external_call,
    get_store,
    record_event,
    span,
    trace,
)
from app.observe.store import redact, summarize_payload


@pytest.fixture()
def store(tmp_path):
    st = configure(tmp_path / "obs.db", max_body_chars=200)
    yield st
    disable()


def test_schema_and_stats(store):
    stats = store.stats()
    assert stats["counts"] == {"obs_meta": 1, "obs_traces": 0, "obs_spans": 0, "obs_events": 0}
    assert stats["max_body_chars"] == 200
    # 幂等：重复初始化不能报错，也不能清空数据
    store.init_schema()
    assert store.stats()["schema_version"] >= 1


def test_trace_span_event_roundtrip(store):
    with trace("qa.run", kind="qa", question="房东不退押金怎么办？", model="m", provider="p") as tr:
        assert tr.id.startswith("tr_")
        with span("retrieval.search", type="retrieval", request={"query": "押金"}) as sp:
            assert sp.id.startswith("sp_")
            sp.finish(response={"count": 2})
        record_event({"ts": 0.5, "session": "s1", "seq": 1, "event": "decision", "tool": "submit_plan"})
        tr.finish(status="passed", answer="答案", rounds=2, tokens=99, citations=2)

    data = store.get_trace(tr.id)
    assert data["status"] == "passed"
    assert data["rounds"] == 2
    assert data["citations"] == 2
    assert data["latency_ms"] >= 0
    assert len(data["spans"]) == 1
    sp = data["spans"][0]
    assert sp["type"] == "retrieval"
    assert json.loads(sp["request"])["query"] == "押金"
    assert json.loads(sp["response"])["count"] == 2
    assert [e["event"] for e in data["events"]] == ["decision"]
    assert data["events"][0]["payload"]["tool"] == "submit_plan"


def test_redact_keeps_normal_params():
    payload = {
        "api_key": "nvapi-secret",
        "max_tokens": 16384,
        "messages": [{"role": "user", "content": "hi"}],
        "nested": {"Authorization": "Bearer x", "top_p": 0.9},
    }
    out = redact(payload)
    assert out["api_key"] == "***"
    assert out["nested"]["Authorization"] == "***"
    # 关键：max_tokens 含 token 子串，但不是密钥，不能被误打码
    assert out["max_tokens"] == 16384
    assert out["nested"]["top_p"] == 0.9
    assert out["messages"][0]["content"] == "hi"


def test_long_request_is_truncated(store):
    big = "法" * 500
    with trace("qa.run") as tr:
        with span("x", type="span", request={"text": big}) as sp:
            sp.finish(response={"text": big})
    data = store.get_trace(tr.id)
    sp = data["spans"][0]
    assert sp["truncated"] == 1
    assert sp["request_chars"] > 200
    assert "[已截断" in sp["request"]
    assert len(sp["request"]) < 400


def test_embedding_response_is_summarized():
    body = {
        "object": "list",
        "model": "nvidia/nemotron-3.5-embed-8b",
        "usage": {"prompt_tokens": 12, "total_tokens": 12},
        "data": [{"index": 0, "embedding": [0.1] * 4096}],
    }
    out = summarize_payload(body, "embedding")
    assert out["vector_count"] == 1
    assert out["dim"] == 4096
    assert len(out["preview"]) == 5
    assert "data" not in out
    assert len(json.dumps(out)) < 400
    # 非 embedding 类型原样返回，不做压缩
    assert summarize_payload(body, "generation") is body


def test_external_call_without_trace_creates_standalone(store):
    with external_call(
        "nvidia.embedding",
        "embedding",
        provider="nvidia",
        model="embed-model",
        endpoint="https://example/embeddings",
        request={"input": ["q"], "api_key": "nvapi-x"},
    ) as call:
        call.respond(status_code=200, body={"data": [], "usage": {"prompt_tokens": 7}})

    listed = store.list_traces(kind="external")
    assert listed["total"] == 1
    tid = listed["items"][0]["id"]
    data = store.get_trace(tid)
    assert data["status"] == "ok"
    assert data["tokens_in"] == 7
    assert data["external_calls"] == 1
    sp = data["spans"][0]
    assert sp["type"] == "embedding"
    assert sp["status_code"] == 200
    assert "nvapi-x" not in (sp["request"] or "")


def test_failed_call_marks_span_and_trace(store):
    with trace("qa.run") as tr:
        with external_call("chat.completions", "generation", request={"messages": []}) as call:
            call.respond(status_code=429, body="rate limited", error="HTTP 429")
    data = store.get_trace(tr.id)
    assert data["spans"][0]["status"] == "error"
    assert data["errors"] == 1
    assert data["status"] == "incomplete"  # 调用方未 finish，兜底收尾


def test_call_listing_and_detail(store):
    with trace("qa.run") as tr:
        with external_call("chat.completions", "generation", model="deepseek", request={"messages": []}) as call:
            call.respond(
                status_code=200,
                body={"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 3}},
            )
    listing = store.list_calls(limit=10)
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["model"] == "deepseek"
    assert item["input_tokens"] == 5
    assert item["output_tokens"] == 3
    assert item["trace_id"] == tr.id
    detail = store.get_call(item["id"])
    assert json.loads(detail["response"])["choices"][0]["message"]["content"] == "ok"


def test_overview_and_timeseries(store):
    for i, status in enumerate(["passed", "give_up", "error"]):
        with trace("qa.run", kind="chat", session_id=f"s{i}") as tr:
            with external_call("chat.completions", "generation", request={}) as call:
                call.respond(status_code=500 if status == "error" else 200, body={}, error="" if status != "error" else "x")
            tr.finish(status=status)
    ov = store.overview(24)
    assert ov["traces"]["total"] == 3
    assert ov["traces"]["sessions"] == 3
    assert ov["traces"]["by_status"] == {"passed": 1, "give_up": 1, "error": 1}
    assert ov["external"]["total"] == 3
    assert ov["external"]["errors"] == 1
    series = store.timeseries(24, 12)
    assert len(series["buckets"]) == 12
    assert sum(b["traces"] for b in series["buckets"]) == 3


def test_disabled_observation_is_noop(tmp_path):
    disable()
    with trace("qa.run") as tr:
        assert tr.id == ""
        with span("x") as sp:
            sp.finish(response={"a": 1})
        record_event({"event": "x"})
        tr.finish(status="passed")
    assert get_store() is None


def test_engine_writes_trace_end_to_end(store, index_ready):
    """引擎埋点：一次真实（假模型）作答必须留下完整链路。"""
    from app.config import load_config
    from app.loop.driver import FakeDriver
    from app.loop.engine import Engine

    cfg = load_config()
    cfg.retrieval.vector_enabled = False
    cfg.retrieval.rerank_enabled = False
    # 测试轨迹单独落盘：默认会写进 logs/traces.jsonl 并污染真实运行统计
    res = Engine(cfg, driver=FakeDriver("normal")).run(
        "定金和订金有什么区别？", trace_dir="logs/test", trace_source="test"
    )

    assert res.trace_id.startswith("tr_")
    data = store.get_trace(res.trace_id)
    assert data["status"] == res.status
    assert data["kind"] == "qa"
    assert data["question"] == "定金和订金有什么区别？"
    events = [e["event"] for e in data["events"]]
    assert events[0] == "start"
    assert "final" in events
    assert any(s["type"] == "retrieval" for s in data["spans"])


def test_monitor_api(store, admin_client):
    with trace("qa.run", kind="chat", session_id="sess-api", question="测试问题") as tr:
        with external_call("chat.completions", "generation", model="deepseek", request={"messages": []}) as call:
            call.respond(status_code=200, body={"usage": {"prompt_tokens": 4, "completion_tokens": 2}})
        tr.finish(status="passed", answer="答", rounds=1, tokens=6)

    client = admin_client
    assert client.get("/api/monitor/status").json()["enabled"] is True
    overview = client.get("/api/monitor/overview?hours=1").json()
    assert overview["traces"]["total"] >= 1
    traces = client.get("/api/monitor/traces?limit=5").json()
    assert traces["total"] >= 1
    detail = client.get(f"/api/monitor/trace/{tr.id}").json()
    assert detail["question"] == "测试问题"
    assert detail["spans"][0]["request"] == {"messages": []}
    calls = client.get("/api/monitor/calls?type=generation").json()
    assert calls["total"] == 1
    call_id = calls["items"][0]["id"]
    assert client.get(f"/api/monitor/call/{call_id}").json()["model"] == "deepseek"
    assert client.get("/api/monitor/trace/tr_not_exist").status_code == 404
