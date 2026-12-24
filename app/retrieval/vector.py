"""向量检索（可选组件）。

两种后端，接口一致：
  - `nvidia`：调用 NVIDIA NIM `nvidia/nemotron-3.5-embed-1b`（默认，2048 维），
    文档入库用 `input_type=passage`，查询用 `input_type=query`；
  - `local`：sentence-transformers 本地模型，离线可用（原实现，保留不动）。

启用方式：
    config.yaml -> retrieval.vector_enabled: true / vector_backend: nvidia|local
    nvidia 后端需在 .env 提供 NVIDIA_API_KEY；缺 key 时由 Retriever 自动降级为 BM25-only。
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Sequence

import numpy as np

from ..corpus.parser import Article

if TYPE_CHECKING:  # pragma: no cover
    from ..nvidia import NvidiaClient


class VectorIndex:
    def __init__(
        self,
        model_name: str = "nvidia/nemotron-3.5-embed-1b",
        backend: str = "local",
        client: "NvidiaClient | None" = None,
    ) -> None:
        self.model_name = model_name
        self.backend = (backend or "local").strip().lower()
        self.client = client
        self.doc_ids: list[str] = []
        self.matrix: np.ndarray | None = None
        self._model = None
        self.encoder = None
        self.bundle_meta = None

    # ---------------- 本地后端 ----------------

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

    # ---------------- 统一接口 ----------------

    def _encode_docs(self, texts: Sequence[str]) -> np.ndarray:
        if self.backend == "nvidia":
            if self.client is None:
                raise RuntimeError("nvidia 向量后端缺少客户端")
            # 纯文本语料：input_type=passage 与查询侧 query 必须成对使用
            return self.client.embed(list(texts), input_type=self.client.cfg.input_type_doc)
        model = self._load_model()
        emb = model.encode(list(texts), normalize_embeddings=True, show_progress_bar=False)
        return np.asarray(emb, dtype=np.float32)

    def _encode_query(self, query: str) -> np.ndarray:
        if self.backend == 'onnx':
            from .onnx_local import QUERY_PREFIX
            return self.encoder.encode([QUERY_PREFIX + query])[0]
        if self.backend == "nvidia":
            if self.client is None:
                raise RuntimeError("nvidia 向量后端缺少客户端")
            return self.client.embed([query], input_type=self.client.cfg.input_type_query)[0]
        model = self._load_model()
        return np.asarray(model.encode([query], normalize_embeddings=True)[0], dtype=np.float32)

    def build(self, articles: Sequence[Article]) -> "VectorIndex":
        self.doc_ids = [a.id for a in articles]
        texts = [a.text for a in articles]
        self.matrix = np.asarray(self._encode_docs(texts), dtype=np.float32)
        return self

    def search(self, query: str, top_k: int = 8) -> list[tuple[str, float]]:
        if self.matrix is None or not self.doc_ids:
            return []
        q = self._encode_query(query)
        if self.matrix.shape[1] != q.shape[0]:
            raise RuntimeError(
                f"向量维度不一致：索引 {self.matrix.shape[1]} 维，查询 {q.shape[0]} 维。"
                "通常是切换了 embed 模型却没重建索引，请重新执行 python -m app.cli ingest"
            )
        scores = self.matrix @ q
        idx = np.argsort(-scores)[:top_k]
        return [(self.doc_ids[i], float(scores[i])) for i in idx]

    # ---------------- 持久化 ----------------

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        np.savez(
            p,
            doc_ids=np.array(self.doc_ids, dtype=object),
            matrix=self.matrix,
            # 记录模型与后端：换模型后维度可能变，加载时要能判断索引是否过期
            meta=np.array([self.model_name, self.backend], dtype=object),
        )

    @classmethod
    def load(
        cls,
        path: str | Path,
        model_name: str,
        backend: str = "local",
        client: "NvidiaClient | None" = None,
    ) -> "VectorIndex":
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"向量索引不存在: {p}")
        data = np.load(p, allow_pickle=True)
        obj = cls(model_name, backend=backend, client=client)
        obj.doc_ids = list(data["doc_ids"])
        obj.matrix = data["matrix"]
        if "meta" in data.files:
            saved_model, saved_backend = (list(data["meta"]) + ["", ""])[:2]
            if saved_backend and saved_backend != obj.backend:
                raise RuntimeError(
                    f"向量索引由 {saved_backend} 后端构建，当前配置是 {obj.backend}；"
                    "请重建索引：python -m app.cli ingest"
                )
            if saved_model and saved_model != model_name:
                raise RuntimeError(
                    f"向量索引由 {saved_model} 构建，当前配置是 {model_name}；"
                    "请重建索引：python -m app.cli ingest"
                )
        return obj
