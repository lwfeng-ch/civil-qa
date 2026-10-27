"""精排（可选）：对「查询—条文」逐对打分。

召回负责「不漏」，精排负责「排准」。两种后端：
  - `nvidia`：NVIDIA NIM `nvidia/nemotron-3.5-rerank-8b`，走 retrieval 端点，
    返回 logit（可负），分值只用于排序，不与 RRF 分数混用；
  - `local`：sentence-transformers 的 CrossEncoder（原实现，保留）。

注意：rerank 会覆盖 `hit.score`，因此把原分先存进 `features["pre_rerank_score"]`，
否则轨迹里「为什么这条排第一」就不可复现了。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from ..config import Config
    from ..nvidia import NvidiaClient
    from .hybrid import SearchHit


class CrossEncoderReranker:
    def __init__(self, model_name: str = "BAAI/bge-reranker-base") -> None:
        self.model_name = model_name
        self._model = None

    def _load(self):
        if self._model is None:
            try:
                from sentence_transformers import CrossEncoder
            except ImportError as e:  # pragma: no cover
                raise RuntimeError(
                    "未安装 sentence-transformers，无法启用精排。"
                    "请 pip install sentence-transformers 或关闭 retrieval.rerank_enabled"
                ) from e
            self._model = CrossEncoder(self.model_name)
        return self._model

    def rerank(self, query: str, hits: list["SearchHit"], top_k: int) -> list["SearchHit"]:
        if not hits:
            return hits
        model = self._load()
        pairs = [(query, h.article.text) for h in hits]
        scores = model.predict(pairs, show_progress_bar=False)
        for h, s in zip(hits, scores):
            h.features["pre_rerank_score"] = h.score
            h.features["rerank"] = float(s)
            h.score = float(s)
        return sorted(hits, key=lambda h: -h.score)[:top_k]


class NvidiaReranker:
    """NVIDIA reranking 端点客户端。

    passages 结构为 [{"text": ...}]；多模态场景可追加 `image` 字段（base64 data URL），
    本项目语料是纯文本，不构造 image，但保留该能力供扩展。
    """

    def __init__(self, client: "NvidiaClient") -> None:
        self.client = client

    def rerank(self, query: str, hits: list["SearchHit"], top_k: int) -> list["SearchHit"]:
        if not hits:
            return hits
        passages = [{"text": h.article.text} for h in hits]
        # top_n 交给服务端裁剪；传 None 时由服务端返回全量排序
        ranked = self.client.rerank(query, passages, top_n=min(len(hits), max(top_k, 1)))

        ordered: list["SearchHit"] = []
        used: set[int] = set()
        for idx, score in ranked:
            if idx < 0 or idx >= len(hits) or idx in used:
                continue
            used.add(idx)
            h = hits[idx]
            h.features["pre_rerank_score"] = h.score
            h.features["rerank"] = round(score, 4)
            h.score = float(score)
            ordered.append(h)

        # 服务端只回部分结果时，按原顺序补齐，避免候选被静默丢弃
        for i, h in enumerate(hits):
            if i not in used:
                ordered.append(h)
        return ordered[:top_k]


def build_reranker(cfg: "Config", client: "NvidiaClient | None" = None):
    """按配置返回精排器；不可用时返回 None，检索自动退化为纯融合排序。"""
    if not getattr(cfg.retrieval, "rerank_enabled", False):
        return None
    backend = (getattr(cfg.retrieval, "rerank_backend", "local") or "local").strip().lower()
    if backend == "nvidia":
        if client is None:
            return None
        if not client.available:
            return None
        return NvidiaReranker(client)
    return CrossEncoderReranker(cfg.retrieval.rerank_model)
