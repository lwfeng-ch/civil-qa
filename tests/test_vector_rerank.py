# -*- coding: utf-8 -*-
"""向量检索与精排的**离线**单测补全。

为什么单独一个文件
------------------
`vector.py` 与 `rerank.py` 的纯函数（`minmax` / `apply_fusion`）已在
`tests/test_retrieval.py` 覆盖，但**三个类的实例方法**（`VectorIndex` /
`CrossEncoderReranker` / `NvidiaReranker`）以及 `build_reranker` 的装配分支
一条都没被测到 —— 这两个文件的分支覆盖率因此只有 41% / 53%，成为全仓最低点。

低覆盖的真实原因不是「没写测试」，而是「这两个组件默认要连 NVIDIA 端点」。
但**它们的正确性绝大部分与网络无关**：
  - 维度不一致必须报错而不是算出无意义相似度；
  - 后端/模型换了却沿用旧索引必须拦住；
  - 服务端只回部分结果时，未打分候选不能被静默判成最差；
  - 端点返回的 index 越界必须丢弃而不是 IndexError。

这些全是确定性分支，可以用替身完整覆盖，**不需要也不应该出网**
（本仓验证纪律：需要验证 NVIDIA 请求构造的用例一律 monkeypatch HTTP 层）。

覆盖边界（诚实声明）
--------------------
本文件不覆盖真正的网络路径，也不 mock `sentence_transformers` 的模型推理：

  - `VectorIndex._load_model` / `CrossEncoderReranker._load` 的 ImportError 分支
    已由源码 `# pragma: no cover` 标注为不可测（依赖是否安装决定，不是逻辑分支）；
  - `sentence-transformers` 未安装，本地后端用替身注入 `_model` 绕过模型加载；
  - 端点侧的 HTTP 请求构造由 `tests/test_nvidia.py` 负责，本文件只测「拿到响应之后」。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from app.retrieval.rerank import (
    CrossEncoderReranker,
    NvidiaReranker,
    build_reranker,
)
from app.retrieval.vector import VectorIndex


# ---------------------------------------------------------------- 替身


class _Article:
    """只带 id / text 的条文替身：两个组件都只用到这两个字段。"""

    def __init__(self, aid: str, text: str = "") -> None:
        self.id = aid
        self.text = text or f"正文-{aid}"


class _Hit:
    """最小 SearchHit 替身（与 tests/test_retrieval.py 的 _Hit 同构）。

    `fused` 可选：`apply_fusion` 的 score 融合优先读它，缺失时退回 `rrf`。
    """

    def __init__(self, aid: str, score: float = 0.0, rrf: float = 0.0, fused: float | None = None) -> None:
        self.article = _Article(aid)
        self.score = score
        self.features: dict = {"rrf": rrf}
        if fused is not None:
            self.features["fused"] = fused


class _FakeEmbedClient:
    """假 NVIDIA 客户端：只实现 VectorIndex 用到的 embed()。

    `cfg` 必须有 input_type_doc / input_type_query —— 源码就是这么读的，
    少一个字段会让测试通过而真实调用失败，所以替身要照着真实结构造。
    """

    def __init__(self, dim: int = 4, doc_vec: list[float] | None = None) -> None:
        self.dim = dim
        self.doc_vec = doc_vec
        self.calls: list[tuple[int, str]] = []
        self.cfg = type(
            "C",
            (),
            {"input_type_doc": "passage", "input_type_query": "query"},
        )()

    def embed(self, texts, input_type="passage"):
        self.calls.append((len(texts), input_type))
        if input_type == self.cfg.input_type_query:
            vec = self.doc_vec if self.doc_vec is not None else [1.0] + [0.0] * (self.dim - 1)
            return np.asarray([vec], dtype=np.float32)
        # passage：每条给一个正交/可区分的向量，便于断言排序
        out = []
        for i, _ in enumerate(texts):
            v = [0.0] * self.dim
            v[i % self.dim] = 1.0
            out.append(v)
        return np.asarray(out, dtype=np.float32)


class _FakeRerankClient:
    """假 rerank 客户端：返回 [(index, logit)]，与真实端点解析后的结构一致。

    `available` 是 `build_reranker` 的装配判据，替身必须带上。
    """

    def __init__(self, scores: list[float] | None = None, available: bool = True) -> None:
        self.scores = scores
        self.available = available
        self.calls = 0

    def rerank(self, query, passages):
        self.calls += 1
        scores = self.scores if self.scores is not None else [0.1 * i for i in range(len(passages))]
        return list(enumerate(scores))


def _cfg(**retrieval):
    """构造一个只带 retrieval 节的伪 Config。

    `rerank.py` 的 `_weight` / `_fusion` / `_need_spread` 都用 `getattr(..., 默认值)`，
    所以这里的属性可以是任意子集 —— 但**默认值必须显式给**，
    否则测的是 fallback 而不是配置路径。
    """
    base = dict(
        top_k=10,
        rrf_k=60,
        rerank_candidates=50,
        rerank_weight=0.7,
        rerank_fusion="score",
        rerank_min_spread=0.5,
        rerank_enabled=True,
        rerank_backend="nvidia",
        rerank_model="nvidia/nemotron-3.5-rerank-8b",
        vector_enabled=True,
        vector_backend="nvidia",
        vector_model="nvidia/nemotron-3.5-embed-1b",
    )
    base.update(retrieval)
    return type("Cfg", (), {"retrieval": type("R", (), base)()})()


# ================================================================
# VectorIndex —— 编码
# ================================================================


def test_vector_encode_docs_uses_passage_input_type():
    """入库必须走 passage：与查询侧 query 成对使用，混用会得到无意义相似度。"""
    client = _FakeEmbedClient(dim=3)
    idx = VectorIndex("m", backend="nvidia", client=client)
    out = idx._encode_docs(["a", "b"])

    assert out.shape == (2, 3)
    assert client.calls == [(2, "passage")]


def test_vector_encode_query_uses_query_input_type():
    client = _FakeEmbedClient(dim=3)
    idx = VectorIndex("m", backend="nvidia", client=client)
    out = idx._encode_query("问题")

    assert out.shape == (3,)
    assert client.calls == [(1, "query")]


def test_vector_nvidia_backend_without_client_raises():
    """缺 client 必须报错，不能静默返回空结果 —— 那会让检索层悄悄退回 BM25。"""
    idx = VectorIndex("m", backend="nvidia", client=None)

    with pytest.raises(RuntimeError, match="缺少客户端"):
        idx._encode_docs(["a"])

    with pytest.raises(RuntimeError, match="缺少客户端"):
        idx._encode_query("q")


def test_vector_build_sets_doc_ids_and_matrix():
    client = _FakeEmbedClient(dim=2)
    idx = VectorIndex("m", backend="nvidia", client=client)
    arts = [_Article("A"), _Article("B"), _Article("C")]
    built = idx.build(arts)

    assert built is idx                      # build 返回自身，便于链式调用
    assert idx.doc_ids == ["A", "B", "C"]
    assert idx.matrix.shape == (3, 2)
    assert idx.matrix.dtype == np.float32


# ================================================================
# VectorIndex —— 检索
# ================================================================


def test_vector_search_returns_empty_before_build():
    """未建索引时返回空列表而不是抛错：调用方据此判断「这一路没有结果」。"""
    idx = VectorIndex("m", backend="nvidia", client=_FakeEmbedClient())
    assert idx.search("q") == []

    idx.doc_ids = ["A"]
    idx.matrix = None
    assert idx.search("q") == []


def test_vector_search_ranks_by_dot_product():
    client = _FakeEmbedClient(dim=2, doc_vec=[1.0, 0.0])
    idx = VectorIndex("m", backend="nvidia", client=client)
    idx.doc_ids = ["A", "B"]
    # A 与查询 [1,0] 同向（点积 1.0），B 正交（点积 0.0）
    idx.matrix = np.asarray([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32)

    hits = idx.search("q", top_k=2)

    assert [h[0] for h in hits] == ["A", "B"]
    assert hits[0][1] == pytest.approx(1.0)
    assert hits[1][1] == pytest.approx(0.0)


def test_vector_search_respects_top_k():
    idx = VectorIndex("m", backend="nvidia", client=_FakeEmbedClient(dim=4))
    idx.doc_ids = ["A", "B", "C", "D"]
    idx.matrix = np.eye(4, dtype=np.float32)

    assert len(idx.search("q", top_k=2)) == 2
    # top_k 大于候选数时按实际数量返回，不补空
    assert len(idx.search("q", top_k=99)) == 4


def test_vector_search_dimension_mismatch_raises_with_hint():
    """换 embed 模型却没重建索引 —— 这是最沉默的失效，必须报错并给重建命令。"""
    client = _FakeEmbedClient(dim=4)
    idx = VectorIndex("m", backend="nvidia", client=client)
    idx.doc_ids = ["A"]
    idx.matrix = np.zeros((1, 8), dtype=np.float32)   # 索引 8 维，查询 4 维

    with pytest.raises(RuntimeError, match="维度不一致") as ei:
        idx.search("q")
    assert "ingest" in str(ei.value)


# ================================================================
# VectorIndex —— 持久化
# ================================================================


def test_vector_save_load_roundtrip(tmp_path: Path):
    idx = VectorIndex("nvidia/nemotron-3.5-embed-1b", backend="nvidia")
    idx.doc_ids = ["A", "B"]
    idx.matrix = np.asarray([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32)
    path = tmp_path / "v.npz"
    idx.save(path)

    assert path.exists()
    loaded = VectorIndex.load(path, "nvidia/nemotron-3.5-embed-1b", backend="nvidia")

    assert loaded.doc_ids == ["A", "B"]
    assert np.allclose(loaded.matrix, idx.matrix)
    # meta 两个字段都要落盘：缺 backend 就无法在加载时发现后端切换
    assert loaded.model_name == "nvidia/nemotron-3.5-embed-1b"
    assert loaded.backend == "nvidia"


def test_vector_save_creates_parent_dirs(tmp_path: Path):
    idx = VectorIndex("m", backend="nvidia")
    idx.doc_ids, idx.matrix = ["A"], np.zeros((1, 2), dtype=np.float32)
    nested = tmp_path / "deep" / "dir" / "v.npz"
    idx.save(nested)
    assert nested.exists()


def test_vector_load_missing_file_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError, match="向量索引不存在"):
        VectorIndex.load(tmp_path / "nope.npz", "m")


def test_vector_load_rejects_model_change(tmp_path: Path):
    """换模型但沿用旧索引：向量空间不兼容，混用比直接降级更危险。"""
    idx = VectorIndex("old-model", backend="nvidia")
    idx.doc_ids, idx.matrix = ["A"], np.zeros((1, 2), dtype=np.float32)
    path = tmp_path / "v.npz"
    idx.save(path)

    with pytest.raises(RuntimeError, match="old-model") as ei:
        VectorIndex.load(path, "new-model", backend="nvidia")
    assert "重建索引" in str(ei.value)


def test_vector_load_tolerates_missing_meta(tmp_path: Path):
    """旧索引没有 meta 字段时不能崩：它只少了「同源校验」，不影响检索本身。"""
    path = tmp_path / "old.npz"
    np.savez(
        path,
        doc_ids=np.array(["A", "B"], dtype=object),
        matrix=np.ones((2, 2), dtype=np.float32),
    )

    idx = VectorIndex.load(path, "any-model", backend="nvidia")

    assert idx.doc_ids == ["A", "B"]


def test_vector_load_checks_backend_before_model(tmp_path: Path):
    """两项都不同时先报后端 —— 后端不同意味着向量语义完全不同，这是更根本的不一致。"""
    idx = VectorIndex("m1", backend="nvidia")
    idx.doc_ids, idx.matrix = ["A"], np.zeros((1, 2), dtype=np.float32)
    path = tmp_path / "v.npz"
    idx.save(path)

    with pytest.raises(RuntimeError, match="由 nvidia 后端构建"):
        VectorIndex.load(path, "m2", backend="local")


# ================================================================
# NvidiaReranker
# ================================================================


def test_nvidia_reranker_empty_hits_short_circuits():
    """空候选不消耗一次端点调用 —— 这是真实的配额成本。"""
    client = _FakeRerankClient()
    rr = NvidiaReranker(client, _cfg())

    assert rr.rerank("q", [], 10) == []
    assert client.calls == 0


def test_nvidia_reranker_records_pre_rerank_score():
    """原始分必须留痕：否则事后无法判断名次是模型给的还是融合给的。"""
    hits = [_Hit("A", score=0.02, rrf=0.02, fused=0.02),
            _Hit("B", score=0.01, rrf=0.01, fused=0.01)]
    rr = NvidiaReranker(_FakeRerankClient([-2.9, -2.6]), _cfg(rerank_weight=1.0))

    out = rr.rerank("q", hits, 10)

    assert out[0].features["pre_rerank_score"] == pytest.approx(0.02)
    assert all("rerank_raw" in h.features for h in hits)


def test_nvidia_reranker_drops_out_of_range_index():
    """端点返回越界 index 必须丢弃而不是 IndexError —— 服务端结构变化时不能整题崩。"""
    class _BadIndex:
        available = True

        def rerank(self, query, passages):
            return [(0, -2.9), (99, -2.8)]      # 99 越界

    hits = [_Hit("A", 0.02, 0.02, fused=0.02)]
    rr = NvidiaReranker(_BadIndex(), _cfg(rerank_min_spread=0.0, rerank_weight=1.0))

    out = rr.rerank("q", hits, 10)

    assert len(out) == 1
    assert out[0].features["rerank_raw"] == pytest.approx(-2.9)


def test_nvidia_reranker_applies_top_k():
    hits = [_Hit(x, 0.03 - i * 0.01, 0.03 - i * 0.01, fused=0.03 - i * 0.01)
            for i, x in enumerate(["A", "B", "C"])]
    rr = NvidiaReranker(_FakeRerankClient([-2.9, -2.7, -2.5]),
                        _cfg(rerank_min_spread=0.0, rerank_weight=1.0))

    assert len(rr.rerank("q", hits, 2)) == 2


def test_nvidia_reranker_without_cfg_sorts_by_raw_score():
    """无 cfg 的独立使用路径（源码标了 no cover）：按原始分排序，也是要能跑通的。"""
    hits = [_Hit("A", 0.0, 0.0), _Hit("B", 0.0, 0.0)]
    raw = _FakeRerankClient([-3.0, -2.0])
    rr = NvidiaReranker(raw, None)

    out = rr.rerank("q", hits, 10)

    assert [h.article.id for h in out] == ["B", "A"]
    assert rr.last_meta == {"spread": 0.0}


def test_nvidia_reranker_low_spread_keeps_rrf_order():
    """判别力不足时整批跳过：本仓实测该模型在租赁 vs 融资租赁上 gap 为负。"""
    hits = [_Hit("A", 0.03, 0.03, fused=0.03),
            _Hit("B", 0.02, 0.02, fused=0.02),
            _Hit("C", 0.01, 0.01, fused=0.01)]
    # spread = 0.01 远小于默认 rerank_min_spread=0.5
    rr = NvidiaReranker(_FakeRerankClient([-2.80, -2.805, -2.81]), _cfg())

    out = rr.rerank("q", hits, 10)

    assert [h.article.id for h in out] == ["A", "B", "C"]
    assert rr.last_meta["rerank_skipped"] == "low_spread"


# ================================================================
# CrossEncoderReranker（本地后端）
# ================================================================


class _FakeCrossEncoder:
    """替身模型：`predict` 返回与 pairs 等长的分数，绕开 sentence-transformers。"""

    def __init__(self, scores):
        self.scores = scores

    def predict(self, pairs, show_progress_bar=False):  # noqa: ARG002
        return list(self.scores[: len(pairs)])


def test_cross_encoder_reranker_empty_hits_short_circuits():
    rr = CrossEncoderReranker("m", _cfg())
    rr._model = _FakeCrossEncoder([])

    assert rr.rerank("q", [], 10) == []


def test_cross_encoder_reranker_fuses_with_cfg():
    """两个后端必须共用同一套归一与融合，否则「换后端」会成为未记录的实验变量。"""
    hits = [_Hit("A", 0.02, 0.02, fused=0.02),
            _Hit("B", 0.01, 0.01, fused=0.01)]
    rr = CrossEncoderReranker("m", _cfg(rerank_min_spread=0.0, rerank_weight=1.0))
    rr._model = _FakeCrossEncoder([-2.9, -2.5])     # B 更高

    out = rr.rerank("q", hits, 10)

    assert [h.article.id for h in out] == ["B", "A"]
    assert rr.last_meta["fusion"] == "score"
    assert all("pre_rerank_score" in h.features for h in hits)


def test_cross_encoder_reranker_without_cfg_sorts_by_score():
    hits = [_Hit("A", 0.0, 0.0), _Hit("B", 0.0, 0.0)]
    rr = CrossEncoderReranker("m", None)
    rr._model = _FakeCrossEncoder([-3.0, -1.0])

    out = rr.rerank("q", hits, 10)

    assert [h.article.id for h in out] == ["B", "A"]


def test_cross_encoder_reranker_respects_top_k():
    hits = [_Hit(x, 0.0, 0.0) for x in ["A", "B", "C"]]
    rr = CrossEncoderReranker("m", _cfg(rerank_min_spread=0.0))
    rr._model = _FakeCrossEncoder([0.1, 0.2, 0.3])

    assert len(rr.rerank("q", hits, 2)) == 2


# ================================================================
# build_reranker —— 装配分支（每一支都对应一种部署形态）
# ================================================================


def test_build_reranker_disabled_returns_none():
    assert build_reranker(_cfg(rerank_enabled=False)) is None


def test_build_reranker_nvidia_without_client_returns_none():
    """缺 client 时返回 None，检索自动退化为纯融合排序（可降级依赖）。"""
    assert build_reranker(_cfg(rerank_backend="nvidia"), client=None) is None


def test_build_reranker_nvidia_client_unavailable_returns_none():
    """client 存在但无 key（available=False）同样退化，不抛错。"""
    client = _FakeRerankClient(available=False)
    assert build_reranker(_cfg(rerank_backend="nvidia"), client=client) is None


def test_build_reranker_nvidia_available_returns_nvidia_reranker():
    client = _FakeRerankClient(available=True)
    rr = build_reranker(_cfg(rerank_backend="nvidia"), client=client)

    assert isinstance(rr, NvidiaReranker)
    assert rr.client is client


def test_build_reranker_local_backend_returns_cross_encoder():
    rr = build_reranker(_cfg(rerank_backend="local", rerank_model="BAAI/bge-reranker-base"))

    assert isinstance(rr, CrossEncoderReranker)
    assert rr.model_name == "BAAI/bge-reranker-base"


def test_build_reranker_unknown_backend_falls_back_to_local():
    """未知 backend 按 local 处理：拼错不该让整条检索链消失。"""
    rr = build_reranker(_cfg(rerank_backend="typo"))
    assert isinstance(rr, CrossEncoderReranker)


# ================================================================
# 端到端接缝：两个组件与 apply_fusion 的契约一致
# ================================================================


def test_both_backends_produce_identical_order_on_identical_scores():
    """同一批分数给两个后端，最终名次必须一致 —— 这是「换后端不算实验变量」的守卫。"""
    def build():
        return [_Hit("A", 0.03, 0.03, fused=0.03),
                _Hit("B", 0.02, 0.02, fused=0.02),
                _Hit("C", 0.01, 0.01, fused=0.01)]

    scores = [-2.9, -2.5, -2.7]
    cfg = _cfg(rerank_min_spread=0.0, rerank_weight=1.0)

    nv = NvidiaReranker(_FakeRerankClient(scores), cfg)
    out_nv = nv.rerank("q", build(), 10)

    ce = CrossEncoderReranker("m", cfg)
    ce._model = _FakeCrossEncoder(scores)
    out_ce = ce.rerank("q", build(), 10)

    assert [h.article.id for h in out_nv] == [h.article.id for h in out_ce]


def test_fusion_meta_shape_is_stable_across_backends():
    """两个后端的 last_meta 键集合一致，页面与轨迹才能统一渲染。"""
    scores = [-2.9, -2.5]
    cfg = _cfg(rerank_min_spread=0.0)

    nv = NvidiaReranker(_FakeRerankClient(scores), cfg)
    nv.rerank("q", [_Hit("A", 0.02, 0.02, fused=0.02), _Hit("B", 0.01, 0.01, fused=0.01)], 10)

    ce = CrossEncoderReranker("m", cfg)
    ce._model = _FakeCrossEncoder(scores)
    ce.rerank("q", [_Hit("A", 0.02, 0.02, fused=0.02), _Hit("B", 0.01, 0.01, fused=0.01)], 10)

    assert set(nv.last_meta) == set(ce.last_meta)
