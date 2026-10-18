"""精排（可选）：cross-encoder 对「查询—条文」逐对打分。

召回阶段负责「不漏」，精排负责「排准」。1260 条规模下 BM25 已能覆盖大部分问题，
但在口语化提问、跨编混合、条文措辞高度相似（同一章内多条结构雷同）时会明显失准。
此时 cross-encoder 是性价比最高的一层。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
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
            h.features["rerank"] = float(s)
            h.score = float(s)
        return sorted(hits, key=lambda h: -h.score)[:top_k]
