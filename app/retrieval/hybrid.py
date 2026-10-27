"""混合检索：BM25 + 向量 + 元数据先验，经 RRF 融合后按条去重。

三层职责必须分清：
  - 硬过滤（hard filter）：时效状态、法律版本、用户显式条号 —— 错了就是错误答案
  - 软先验（soft prior）  ：编/章路由 —— 只能加权，不能过滤，否则跨编问题召回归零
  - 精排（rerank）        ：cross-encoder 对候选重打分 —— 可选，缺模型时自动跳过
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Sequence

from ..config import Config
from ..corpus.parser import Article, load_jsonl
from ..observe import span as obs_span
from .bm25 import BM25Index, article_numbers_in_query
from .understanding import QueryIntent

log = logging.getLogger(__name__)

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

        # NVIDIA 客户端按需创建：只有启用向量或精排且后端是 nvidia 时才需要 key
        self.nvidia = None
        if self._needs_nvidia(cfg):
            from ..nvidia import NvidiaClient

            self.nvidia = NvidiaClient(cfg.nvidia)

        self.vector = self._init_vector(cfg)
        from .rerank import build_reranker

        self.reranker = build_reranker(cfg, self.nvidia)
        # 外部端点抖动时进入冷却窗口（不是永久熔断）：一次故障只付一次重试代价，
        # 但冷却结束后自动重试，避免「一次 429 让长驻进程此后永不精排」。
        self._rerank_down_until = 0.0
        self._vector_down_until = 0.0
        self.cooldown_s = float(getattr(cfg.retrieval, "degrade_cooldown_s", 60.0) or 60.0)

    # ---------------- 初始化辅助 ----------------

    @staticmethod
    def _needs_nvidia(cfg: Config) -> bool:
        vb = (getattr(cfg.retrieval, "vector_backend", "local") or "local").lower()
        rb = (getattr(cfg.retrieval, "rerank_backend", "local") or "local").lower()
        return (cfg.retrieval.vector_enabled and vb == "nvidia") or (
            getattr(cfg.retrieval, "rerank_enabled", False) and rb == "nvidia"
        )

    def _init_vector(self, cfg: Config):
        """向量检索是可选层：初始化失败只能降级，不能拖垮 BM25 主链路。"""
        if not cfg.retrieval.vector_enabled:
            return None
        from .vector import VectorIndex

        backend = (getattr(cfg.retrieval, "vector_backend", "local") or "local").lower()
        if backend == "nvidia" and (self.nvidia is None or not self.nvidia.available):
            log.warning("vector_enabled=true 但缺少 NVIDIA_API_KEY，已跳过向量召回（退化为 BM25-only）")
            return None

        vp = Path(str(cfg.vectors_path).replace(".npy", ".npz"))
        try:
            if vp.exists():
                return VectorIndex.load(
                    vp, cfg.retrieval.vector_model, backend=backend, client=self.nvidia
                )
            if backend == "nvidia":
                # 远程 embedding 按条计费且有速率限制，不在请求路径上现场构建 1260 条
                log.warning("向量索引不存在，已跳过向量召回；请先执行 python -m app.cli ingest")
                return None
            return VectorIndex(cfg.retrieval.vector_model, backend=backend).build(self.articles)
        except Exception as e:  # noqa: BLE001
            log.warning("向量检索初始化失败，已退化为 BM25-only：%s", e)
            return None

    # ---------------- 对外接口 ----------------

    def search(
        self,
        query: str,
        top_k: int | None = None,
        intent: QueryIntent | None = None,
        use_domain_prior: bool = True,
    ) -> list[SearchHit]:
        """检索一层，并在观测层留一条 span（召回明细是排障最常看的东西）。"""
        with obs_span(
            "retrieval.search",
            type="retrieval",
            request={
                "query": query,
                "top_k": top_k or self.cfg.retrieval.top_k,
                "intent": intent.to_dict() if intent is not None else None,
                "domain_prior": use_domain_prior,
            },
        ) as sp:
            hits = self._search(query, top_k, intent, use_domain_prior)
            sp.finish(
                response={
                    "count": len(hits),
                    "hits": [
                        {
                            "rank": i + 1,
                            "id": h.article.id,
                            "score": round(h.score, 5),
                            "source": h.source,
                            "features": h.features,
                        }
                        for i, h in enumerate(hits)
                    ],
                }
            )
            return hits

    def _search(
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

        if self.vector is not None and time.time() >= self._vector_down_until:
            try:
                vec = self.vector.search(query, top_k=top_k * 3)
            except Exception as e:  # noqa: BLE001
                # 向量是可选层：端点抖动时本轮退回纯词法，不能让整次问答失败
                self._vector_down_until = time.time() + self.cooldown_s
                log.warning(
                    "向量检索失败，%.0fs 内跳过向量层（仅用词法）：%s", self.cooldown_s, e
                )
                vec = []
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

        if self.reranker is not None and len(hits) > top_k and time.time() >= self._rerank_down_until:
            try:
                # 多留 len(explicit) 个位置，保证用户显式点名的条号不会因精排截断而丢失
                reranked = self.reranker.rerank(query, hits, top_k + len(explicit))
                if explicit:
                    # 显式条号是用户的明确请求：始终前置，且保留 article_boost 原分。
                    # 旧实现让精排覆盖全部候选，577 这类被点名的条会被 logit 挤出结果。
                    keep = {e.article.id for e in explicit}
                    merged = list(explicit)
                    merged += [h for h in reranked if h.article.id not in keep]
                    hits = merged
                else:
                    hits = reranked
            except Exception as e:  # noqa: BLE001
                self._rerank_down_until = time.time() + self.cooldown_s
                log.warning(
                    "NVIDIA 精排失败，%.0fs 内退回融合排序：%s", self.cooldown_s, e
                )
        return hits[:top_k]

    @property
    def health(self) -> dict:
        """检索层健康快照：写进轨迹，才能解释「这次为什么没走向量/精排」。"""
        now = time.time()
        return {
            "vector_enabled": self.vector is not None,
            "vector_active": self.vector is not None and now >= self._vector_down_until,
            "rerank_active": self.reranker is not None and now >= self._rerank_down_until,
            "vector_backend": (getattr(self.cfg.retrieval, "vector_backend", "") or ""),
            "rerank_backend": (getattr(self.cfg.retrieval, "rerank_backend", "") or ""),
        }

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
