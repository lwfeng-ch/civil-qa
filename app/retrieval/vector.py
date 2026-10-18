"""向量检索（可选组件）。

默认关闭：未安装 sentence-transformers 时系统退化为 BM25-only，保证零依赖可跑通。
启用方式：
    pip install sentence-transformers faiss-cpu
    config.yaml -> retrieval.vector_enabled: true
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np

from ..corpus.parser import Article


class VectorIndex:
    def __init__(self, model_name: str = "BAAI/bge-small-zh-v1.5") -> None:
        self.model_name = model_name
        self.doc_ids: list[str] = []
        self.matrix: np.ndarray | None = None
        self._model = None

    def _load_model(self):
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as e:  # pragma: no cover
                raise RuntimeError(
                    "未安装 sentence-transformers，请 pip install sentence-transformers 或关闭 vector_enabled"
                ) from e
            self._model = SentenceTransformer(self.model_name)
        return self._model

    def build(self, articles: Sequence[Article]) -> "VectorIndex":
        model = self._load_model()
        self.doc_ids = [a.id for a in articles]
        texts = [a.text for a in articles]
        emb = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        self.matrix = np.asarray(emb, dtype=np.float32)
        return self

    def search(self, query: str, top_k: int = 8) -> list[tuple[str, float]]:
        if self.matrix is None or not self.doc_ids:
            return []
        model = self._load_model()
        q = model.encode([query], normalize_embeddings=True)[0]
        scores = self.matrix @ np.asarray(q, dtype=np.float32)
        idx = np.argsort(-scores)[:top_k]
        return [(self.doc_ids[i], float(scores[i])) for i in idx]

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        np.savez(p, doc_ids=np.array(self.doc_ids, dtype=object), matrix=self.matrix)

    @classmethod
    def load(cls, path: str | Path, model_name: str) -> "VectorIndex":
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"向量索引不存在: {p}")
        data = np.load(p, allow_pickle=True)
        obj = cls(model_name)
        obj.doc_ids = list(data["doc_ids"])
        obj.matrix = data["matrix"]
        return obj
