"""检索层的降级与显式条号保护（离线）。

两条规则值得锁死，否则会在长驻服务里悄悄改变实验结果：
  1. 精排/向量失败只是「本层不可用」，不能让整次检索抛异常；
  2. 用户显式点名的条号（「第577条怎么理解」）不能被精排挤掉——
     article_boost 只影响融合排序，精排会用 logit 覆盖分数。
"""
from __future__ import annotations

import pytest

from app.config import load_config
from app.retrieval.hybrid import Retriever
from app.retrieval.understanding import analyze


@pytest.fixture(scope="module")
def cfg():
    c = load_config()
    if not c.index_path.exists():
        pytest.skip("索引未构建，请先执行 python -m app.cli ingest")
    return c


@pytest.fixture(scope="module")
def retriever(cfg):
    return Retriever(cfg)


class _ExplodingReranker:
    def rerank(self, query, hits, top_k):
        raise RuntimeError("endpoint down")


class _ReverseReranker:
    """把候选按原顺序反向打分：原本排第一的 explicit 条号会变成最后。"""

    def rerank(self, query, hits, top_k):
        for i, h in enumerate(hits):
            h.features["pre_rerank_score"] = h.score
            h.score = float(i)
        return list(reversed(hits))[:top_k]


def test_rerank_failure_degrades_not_raises(cfg, retriever):
    retriever.reranker = _ExplodingReranker()
    retriever._rerank_down_until = 0.0

    # top_k 取小值，保证候选数 > top_k，才会真正触发精排分支
    hits = retriever.search("定金 违约金 租赁 押金", 3)
    assert len(hits) > 0                      # 仍然有结果，只是没精排
    assert retriever.health["rerank_active"] is False   # 进入冷却窗


def test_rerank_cooldown_expires(cfg, retriever):
    retriever.reranker = _ExplodingReranker()
    retriever._rerank_down_until = 0.0
    retriever.search("定金 违约金 租赁 押金", 3)
    assert retriever._rerank_down_until > 0
    # 冷却窗本质是「过期后自动重试」，不是永久熔断
    retriever._rerank_down_until = 0.0
    assert retriever.health["rerank_active"] is True


def test_explicit_article_survives_rerank(cfg, retriever):
    retriever.reranker = _ReverseReranker()
    retriever._rerank_down_until = 0.0
    intent = analyze("第577条规定了什么")
    assert intent.explicit_articles == [577]

    hits = retriever.search("第577条规定了什么", 5, intent=intent)
    assert hits[0].article.article_no == 577
    assert hits[0].source == "article_no"


def test_health_reports_backends(cfg, retriever):
    h = retriever.health
    assert set(h) >= {"vector_enabled", "vector_active", "rerank_active"}
