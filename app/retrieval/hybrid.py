"""混合检索：BM25 + 向量 + 元数据先验，经 RRF 融合后按条去重。

三层职责必须分清：
  - 硬过滤（hard filter）：时效状态、法律版本、用户显式条号 —— 错了就是错误答案
  - 软先验（soft prior）  ：编/章路由 —— 只能加权，不能过滤，否则跨编问题召回归零
  - 精排（rerank）        ：cross-encoder 对候选重打分 —— 可选，缺模型时自动跳过
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Sequence

from ..config import Config
from ..corpus.parser import Article, load_jsonl
from .bm25 import BM25Index, article_numbers_in_query
from .understanding import QueryIntent

_CHAPTER_PREFIX = re.compile(r"^第[一二三四五六七八九十百千零〇两]+章\s*")


def chapter_title(chapter: str) -> str:
    """「第十五章  融资租赁合同」-> 「融资租赁合同」。

    注意不能用 contains 判断：「融资租赁合同」包含「租赁合同」，
    会让章先验错误地同时命中两章，等于没加。
    """
    return _CHAPTER_PREFIX.sub("", (chapter or "").strip()).strip()


@dataclass
class SearchHit:
    article: Article
    score: float
    source: str  # bm25 | vector | hybrid | article_no
    features: dict = field(default_factory=dict)


class Retriever:
    def __init__(self, cfg: Config, articles: Sequence[Article] | None = None) -> None:
        self.cfg = cfg
        self.articles = list(articles) if articles else load_jsonl(cfg.index_path)
        self.by_id = {a.id: a for a in self.articles}
        self.by_no = {a.article_no: a for a in self.articles}
        self.bm25 = BM25Index(cfg.retrieval.bm25_k1, cfg.retrieval.bm25_b)
        if cfg.bm25_path.exists():
            self.bm25 = BM25Index.load(cfg.bm25_path)
        else:
            self.bm25.build(self.articles)

        self.vector = None
        if cfg.retrieval.vector_enabled:
            from .vector import VectorIndex

            vp = Path(str(cfg.vectors_path).replace(".npy", ".npz"))
            if vp.exists():
                self.vector = VectorIndex.load(vp, cfg.retrieval.vector_model)
            else:
                self.vector = VectorIndex(cfg.retrieval.vector_model).build(self.articles)

        self.reranker = None
        if getattr(cfg.retrieval, "rerank_enabled", False):
            from .rerank import CrossEncoderReranker

            self.reranker = CrossEncoderReranker(cfg.retrieval.rerank_model)

    # ---------------- 对外接口 ----------------

    def search(
        self,
        query: str,
        top_k: int | None = None,
        intent: QueryIntent | None = None,
        use_domain_prior: bool = True,
    ) -> list[SearchHit]:
        top_k = top_k or self.cfg.retrieval.top_k
        allowed = self._hard_filter(intent)
        k = self.cfg.retrieval.rrf_k

        fused: dict[str, float] = {}
        sources: dict[str, set[str]] = {}
        ranks: dict[str, dict] = {}

        lexical = self.bm25.search(query, top_k=top_k * 3, allowed=allowed)
        for rank, (doc_id, s) in enumerate(lexical, start=1):
            fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank)
            sources.setdefault(doc_id, set()).add("bm25")
            ranks.setdefault(doc_id, {})["bm25_rank"] = rank
            ranks[doc_id]["bm25"] = round(s, 4)

        if self.vector is not None:
            vec = self.vector.search(query, top_k=top_k * 3)
            for rank, (doc_id, s) in enumerate(vec, start=1):
                if doc_id not in self.by_id:
                    continue
                fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank)
                sources.setdefault(doc_id, set()).add("vector")
                ranks.setdefault(doc_id, {})["vector_rank"] = rank
                ranks[doc_id]["vector"] = round(s, 4)

        # 显式条号通道：用户/模型点名「第X条」，该条必须进候选并置顶
        explicit: list[SearchHit] = []
        for no in sorted(set(article_numbers_in_query(query)) | set(intent.explicit_articles if intent else [])):
            art = self.by_no.get(no)
            if art is not None:
                explicit.append(
                    SearchHit(art, self.cfg.retrieval.article_boost, "article_no", {"explicit": no})
                )

        weighted = {
            doc_id: score * self._prior(self.by_id.get(doc_id), intent, use_domain_prior)
            for doc_id, score in fused.items()
        }
        ranked = sorted(weighted.items(), key=lambda x: x[1], reverse=True)

        hits: list[SearchHit] = explicit[:]
        seen = {h.article.id for h in hits}
        for doc_id, score in ranked:
            if doc_id in seen:
                continue
            art = self.by_id.get(doc_id)
            if art is None:
                continue
            hits.append(
                SearchHit(
                    art,
                    score,
                    "+".join(sorted(sources.get(doc_id, {"hybrid"}))),
                    {
                        "rrf": round(fused[doc_id], 5),
                        "prior": round(self._prior(art, intent, use_domain_prior), 3),
                        **ranks.get(doc_id, {}),
                    },
                )
            )
            seen.add(doc_id)
            if len(hits) >= top_k * 2:
                break

        if self.reranker is not None and len(hits) > top_k:
            hits = self.reranker.rerank(query, hits, top_k)
        return hits[:top_k]

    def get(self, article_id: str) -> Article | None:
        return self.by_id.get(article_id)

    def exists(self, law_abbr: str, no: int) -> bool:
        art = self.by_no.get(no)
        return art is not None and art.law_abbr.strip("《》") == law_abbr.strip("《》")

    # ---------------- 内部 ----------------

    def _hard_filter(self, intent: QueryIntent | None) -> set[str] | None:
        """只做「错了就必错」的过滤。当前语料单一法律，主要是时效状态。"""
        statuses = {a.status for a in self.articles}
        if statuses == {"现行有效"}:
            return None
        return {a.id for a in self.articles if a.status == "现行有效"}

    def _prior(self, art: Article | None, intent: QueryIntent | None, enabled: bool) -> float:
        """编先验 + 章先验，合计上限 1.35，保证先验压不过证据本身。"""
        if art is None or intent is None or not enabled:
            return 1.0
        w = 1.0
        if intent.domains:
            conf = intent.confidence
            w = 1.0 + 0.30 * conf if art.part == intent.top_domain else 1.0 - 0.15 * conf
        if intent.chapters and chapter_title(art.chapter) in intent.chapters:
            w = min(1.35, w * 1.12)
        return w

    def diagnose(self, query: str, intent: QueryIntent | None = None) -> dict:
        """检索诊断：把「为什么召回它」摊开，用于调参与答辩演示。"""
        if intent is None:
            from .understanding import analyze

            intent = analyze(query)
        hits = self.search(query, top_k=self.cfg.retrieval.top_k * 2, intent=intent)
        return {
            "query": query,
            "intent": intent.to_dict() if intent else None,
            "hits": [
                {
                    "rank": i + 1,
                    "id": h.article.id,
                    "score": round(h.score, 5),
                    "source": h.source,
                    "part": h.article.part,
                    "chapter": h.article.chapter,
                    "features": h.features,
                }
                for i, h in enumerate(hits)
            ],
        }
