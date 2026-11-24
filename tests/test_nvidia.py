"""NVIDIA 接入层的契约测试（全部离线，不实际出网）。

锁住三件实测出来的事实，防止后人"优化"时改回去：
  1. 请求体不能带 `extra_body`（那是 OpenAI SDK 的语法糖，裸 HTTP 会 400）；
  2. 纯文本的 modality 必须是 ["text"]，带图才切 text_image；
  3. rerank 返回的是 rankings[].index/logit，不是 OpenAI 的 data[]。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from app.config import NvidiaConfig, load_config
from app.nvidia import NvidiaClient, NvidiaError


def _client(api_key: str = "nvapi-test") -> NvidiaClient:
    cfg = NvidiaConfig(api_key=api_key, embed_batch=2, embed_dimensions=0)
    return NvidiaClient(cfg)


def _fake_embed_response(n: int, dim: int = 8) -> dict:
    return {
        "data": [
            {"index": i, "embedding": [float(i + 1)] * dim} for i in range(n)
        ]
    }


def test_embed_payload_uses_top_level_fields(monkeypatch):
    """extra_body 是 SDK 语法，裸 HTTP 必须把字段放顶层。"""
    client = _client()
    seen: list[dict] = []

    def fake_post(url, payload, timeout=None):
        seen.append({"url": url, "payload": payload})
        return _fake_embed_response(len(payload["input"]))

    monkeypatch.setattr(client, "_post", fake_post)
    client.embed(["条文一", "条文二"], input_type="passage")

    payload = seen[0]["payload"]
    assert "extra_body" not in payload
    assert payload["input_type"] == "passage"
    assert payload["modality"] == ["text"]
    assert payload["truncate"] == "END"
    # 2026-11-24 迁移：旧 3-embed-1b 已下线（HTTP 410），默认换同维度继任者
    assert payload["model"] == "nvidia/nemotron-3.5-embed-1b"
    assert seen[0]["url"].endswith("/embeddings")


def test_embed_switches_modality_only_with_images(monkeypatch):
    client = _client()
    seen: list[dict] = []

    def fake_post(url, payload, timeout=None):
        seen.append(payload)
        return _fake_embed_response(len(payload["input"]))

    monkeypatch.setattr(client, "_post", fake_post)
    client.embed(["有图的段落"], images=["data:image/png;base64,AAA"])

    assert seen[0]["modality"] == ["text_image"]
    assert seen[0]["images"] == ["data:image/png;base64,AAA"]


def test_embed_batches_keep_order_and_normalize(monkeypatch):
    client = _client()
    calls: list[int] = []

    def fake_post(url, payload, timeout=None):
        calls.append(len(payload["input"]))
        return _fake_embed_response(len(payload["input"]))

    monkeypatch.setattr(client, "_post", fake_post)
    matrix = client.embed(["a", "b", "c", "d", "e"], input_type="query")

    # 5 条按 batch=2 分三批；并发跑，批次先后不保证，但总条数必须守恒
    assert sorted(calls) == [1, 2, 2]
    assert matrix.shape == (5, 8)
    norms = np.linalg.norm(matrix, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)   # 余弦检索要求归一化


def test_embed_requires_api_key():
    client = _client(api_key="")
    with pytest.raises(NvidiaError, match="NVIDIA_API_KEY"):
        client.embed(["x"])


def test_embed_count_mismatch_raises(monkeypatch):
    client = _client()

    def fake_post(url, payload, timeout=None):
        return _fake_embed_response(1)   # 少返回一条

    monkeypatch.setattr(client, "_post", fake_post)
    with pytest.raises(NvidiaError, match="条数不符"):
        client.embed(["a", "b"])


def test_rerank_payload_and_parsing(monkeypatch):
    client = _client()
    seen: list[dict] = []

    def fake_post(url, payload, timeout=None):
        seen.append({"url": url, "payload": payload})
        # 服务端按 logit 降序返回，index 1 更相关
        return {"rankings": [{"index": 1, "logit": -1.5}, {"index": 0, "logit": -3.2}]}

    monkeypatch.setattr(client, "_post", fake_post)
    ranked = client.rerank("房东不退押金", [{"text": "甲"}, {"text": "乙"}], top_n=2)

    payload = seen[0]["payload"]
    assert payload["query"] == {"text": "房东不退押金"}
    assert payload["passages"] == [{"text": "甲"}, {"text": "乙"}]
    # 端点不接受 top_n（实测 400 extra_forbidden），裁剪只能客户端做
    assert "top_n" not in payload
    assert seen[0]["url"].endswith("/reranking")
    assert ranked == [(1, -1.5), (0, -3.2)]


def test_rerank_unparsable_response_raises(monkeypatch):
    client = _client()
    monkeypatch.setattr(client, "_post", lambda *a, **k: {"unexpected": True})
    with pytest.raises(NvidiaError, match="无法解析"):
        client.rerank("q", [{"text": "x"}])


def test_vector_index_rejects_backend_change(tmp_path: Path):
    """换后端/换模型后旧索引不可用，必须提示重建，而不是算出错误相似度。"""
    from app.retrieval.vector import VectorIndex

    index = VectorIndex("m1", backend="local")
    index.doc_ids = ["a"]
    index.matrix = np.zeros((1, 4), dtype=np.float32)
    path = tmp_path / "v.npz"
    index.save(path)

    with pytest.raises(RuntimeError, match="重建索引"):
        VectorIndex.load(path, "m1", backend="nvidia")


def test_context_params_from_env(monkeypatch):
    monkeypatch.setenv("CIVIL_QA_CONTEXT_WINDOW", "1000000")
    monkeypatch.setenv("CIVIL_QA_MAX_TOKENS", "16384")
    monkeypatch.setenv("CIVIL_QA_TOP_P", "0.9")
    cfg = load_config()
    assert cfg.llm.context_window == 1_000_000
    assert cfg.llm.max_tokens == 16384
    assert cfg.llm.top_p == 0.9


def test_offline_switch_disables_external_retrieval(monkeypatch):
    monkeypatch.setenv("CIVIL_QA_OFFLINE", "1")
    cfg = load_config()
    assert cfg.retrieval.vector_enabled is False
    assert cfg.retrieval.rerank_enabled is False


def test_api_key_resolution_prefers_env(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-from-env")
    monkeypatch.delenv("CIVIL_QA_API_KEY", raising=False)
    cfg = load_config()
    assert cfg.nvidia.api_key == "nvapi-from-env"
    assert cfg.llm.api_key == "nvapi-from-env"   # 对话模型复用同一密钥


def test_server_side_500_is_distinguished_from_bad_payload(monkeypatch):
    """500 service inference failed 要指向「模型端不可用」，不能让人去改请求体。

    实测依据：缺 input_type 返回 400 并指明字段名；500 说明已进入推理阶段。
    这两类错误混淆过一次，排查方向直接被带偏。
    """
    from app.nvidia import NvidiaClient

    client = _client()
    monkeypatch.setattr(client, "_post", lambda *a, **k: (_ for _ in ()).throw(
        NvidiaError("调用失败（已重试 3 次）: HTTP 500: service inference failed")
    ))
    with pytest.raises(NvidiaError):
        client.embed(["x"], input_type="query")

    hint = NvidiaClient._hint("HTTP 500: service inference failed")
    assert "模型端不可用" in hint
    assert "nemotron-3.5-embed-1b" in hint
    assert NvidiaClient._hint("HTTP 400: unknown field") == ""


class TestContentSafetyFallback:
    """内容安全筛查的批级降级（2026-11-24）。

    背景：nemotron-3.5 系列带内容安全筛查，法律条文（性骚扰、虐待、家庭暴力等）
    会让**整批** 32 条一起返回 HTTP 422 "input rejected by content safety screening"，
    在 ingest 侧表现为「向量索引构建失败」。处置是批失败→逐条重试→被拒条零向量占位。
    """

    def test_batch_422_falls_back_to_per_item(self, monkeypatch, capsys):
        client = _client()
        client.cfg.embed_batch = 3  # 一批 3 条，中间一条被拒

        def fake_post(url, payload, timeout=None):
            texts = payload["input"]
            if len(texts) > 1:
                raise NvidiaError('HTTP 422: {"error": {"message": "input rejected by content safety screening"}}')
            if "敏感条文" in texts[0]:
                raise NvidiaError('HTTP 422: {"error": {"message": "input rejected by content safety screening"}}')
            return {"data": [{"index": 0, "embedding": [1.0, 0.0]}]}

        monkeypatch.setattr(client, "_post", fake_post)
        arr = client.embed(["条文甲", "敏感条文", "条文丙"], input_type="passage")
        assert arr.shape == (3, 2), "被拒条也要占一行，保持行序与输入一致"
        assert np.allclose(arr[0], [1.0, 0.0])
        assert np.allclose(arr[1], [0.0, 0.0]), "被拒条必须是零向量（检索不命中）"
        assert np.allclose(arr[2], [1.0, 0.0])
        assert "内容安全筛查跳过 1/3" in capsys.readouterr().out

    def test_non_safety_error_propagates(self, monkeypatch):
        """429/5xx 等真实故障不得被降级逻辑吞掉。"""
        client = _client()

        def fake_post(url, payload, timeout=None):
            raise NvidiaError("HTTP 500: internal error")

        monkeypatch.setattr(client, "_post", fake_post)
        with pytest.raises(NvidiaError, match="HTTP 500"):
            client.embed(["a", "b"], input_type="passage")

    def test_all_rejected_raises(self, monkeypatch):
        """整批全被拒 = 模型不可用，必须显式失败，不得产出全零索引。"""
        client = _client()

        def fake_post(url, payload, timeout=None):
            raise NvidiaError('HTTP 422: content safety screening')

        monkeypatch.setattr(client, "_post", fake_post)
        with pytest.raises(NvidiaError):
            client.embed(["a", "b"], input_type="passage")
