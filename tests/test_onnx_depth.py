"""本地 ONNX 精排可单独加深，最终裁剪与模型候选深度相互独立。"""
from types import SimpleNamespace

import pytest

from app.config import Config, ConfigError
from app.corpus.parser import Article
from app.retrieval.hybrid import SearchHit
from app.retrieval.rerank import OnnxReranker


def _hits(count):
    return [
        SearchHit(Article("民法典", "民法典", n, str(n), str(n)), .02, "bm25", {"fused": .02})
        for n in range(1, count + 1)
    ]


@pytest.mark.parametrize("raw,expected", [(None, 6), ("2", 2), ("24", 24), ("50", 50)])
def test_depth_frozen_at_initialization_and_independent_of_top_k(monkeypatch, raw, expected):
    env = "CIVIL_QA_ONNX_RERANK_DEPTH"
    if raw is None:
        monkeypatch.delenv(env, raising=False)
    else:
        monkeypatch.setenv(env, raw)
    sizes = []

    def scores(query, texts):
        sizes.append(len(texts))
        return list(range(len(texts)))

    ranker = OnnxReranker(SimpleNamespace(score=scores), Config())
    monkeypatch.setenv(env, "9")
    hits = _hits(55)
    result = ranker.rerank("合同", hits, len(hits))
    prefix = ranker.rerank("合同", _hits(55), 10)
    assert result == hits[:expected][::-1] + hits[expected:]
    assert prefix == result[:10]
    assert all("rerank_raw" not in h.features for h in hits[expected:])
    assert ranker.rerank("合同", _hits(2), 10)[0].article.article_no == 2
    assert sizes == [expected, expected, 2]


@pytest.mark.parametrize("bad", ["-5", "0", "1", "51", "999", "1.5", "unbounded"])
def test_invalid_local_depth_is_rejected(monkeypatch, bad):
    monkeypatch.setenv("CIVIL_QA_ONNX_RERANK_DEPTH", bad)
    with pytest.raises(ConfigError, match="CIVIL_QA_ONNX_RERANK_DEPTH"):
        OnnxReranker(None, Config())
