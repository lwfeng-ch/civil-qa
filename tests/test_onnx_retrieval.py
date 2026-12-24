"""离线守卫：检索模型与启动流程。真权重只在构建和断网容器验证时使用。"""
from __future__ import annotations

import os
import shutil
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from app.config import Config, ROOT, load_config
from app.corpus.parser import Article
from app.retrieval.hybrid import Retriever, SearchHit


@pytest.fixture
def articles():
    return [Article('民法典', '民法典', n, str(n), text) for n, text in enumerate(
        ['租赁合同约定租金', '借款合同约定利息', '技术合同'], 1
    )]


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv('CIVIL_QA_ONNX_DIR', str(tmp_path))
    c = Config()
    c.corpus.index_dir = str(tmp_path)
    r = c.retrieval
    r.vector_enabled = r.rerank_enabled = True
    r.vector_backend = r.rerank_backend = 'onnx'
    r.rerank_candidates = 3
    return c


def test_profile_keeps_offline_guard_and_original_generation(monkeypatch):
    original = load_config()
    monkeypatch.setenv('CIVIL_QA_RETRIEVAL_PROFILE', 'onnx')
    settings = load_config()
    assert settings.retrieval.vector_backend == settings.retrieval.rerank_backend == 'onnx'
    assert not settings.retrieval.vector_enabled and not settings.retrieval.rerank_enabled
    assert settings.llm.model == original.llm.model


def test_missing_bundle_is_visible_without_using_remote_or_rebuilding(cfg, articles):
    r = Retriever(cfg, articles)
    assert r.nvidia is None and r.vector is None and r.reranker is None
    assert r.health['vector_reason'] == 'index_missing'
    assert r.health['rerank_reason'].startswith('init_failed') and r.health['degraded']
    assert r.search('租金')[0].article.id == articles[0].id


def test_vector_cannot_restore_invalid_statute(cfg, articles):
    cfg.retrieval.vector_enabled = cfg.retrieval.rerank_enabled = False
    articles[1].status = '已失效'
    r = Retriever(cfg, articles)
    r.vector = SimpleNamespace(search=lambda *a, **kw: [(articles[1].id, 1.), (articles[2].id, .8)])
    ids = [hit.article.id for hit in r.search('租金')]
    assert articles[1].id not in ids and articles[2].id in ids


def test_index_is_bound_to_text_order_and_bytes(tmp_path, articles):
    from app.retrieval import onnx_local as local
    matrix = np.eye(3, 512, dtype=np.float32)
    local.save_index(tmp_path, articles, matrix)
    assert np.array_equal(local.load_index(tmp_path, articles), matrix)
    with pytest.raises(ValueError):
        local.load_index(tmp_path, articles[::-1])
    articles[0].text += '另有约定'
    with pytest.raises(ValueError):
        local.load_index(tmp_path, articles)
    articles[0].text = '租赁合同约定租金'
    np.save(tmp_path / 'vectors.npy', matrix[::-1])
    with pytest.raises(ValueError):
        local.load_index(tmp_path, articles)
    (tmp_path / 'index.json').write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError):
        local.load_index(tmp_path, articles)
    with pytest.raises(ValueError):
        local.save_index(tmp_path, articles, np.zeros((3, 511)))
    matrix[1, 1] = np.nan
    with pytest.raises(ValueError):
        local.save_index(tmp_path, articles, matrix)


def test_local_ranking_rejects_partial_or_nonfinite_scores(cfg, articles):
    from app.retrieval.rerank import OnnxReranker
    hits = [SearchHit(a, 1.0, 'bm25', {'fused': 1.0}) for a in articles]
    model = SimpleNamespace(score=lambda *a: [1., 2.])
    ranker = OnnxReranker(model, cfg)
    for scores in ([1., 2.], [1., 2., np.nan]):
        model.score = lambda *a: scores
        with pytest.raises(ValueError):
            ranker.rerank('利息', hits, 3)
        assert all(h.features == {'fused': 1.0} and h.score == 1.0 for h in hits)
    model.score = lambda *a: [1., 4., 0.]
    assert ranker.rerank('利息', hits, 3)[0].article == articles[1]
    model.score = lambda *a: [1., 1., 1.]
    assert ranker.rerank('合同', hits, 3) == hits
    assert ranker.last_meta['rerank_skipped'] == 'low_spread'


def test_rerank_preserves_tail_and_limits_work_independently_of_top_k(cfg):
    from app.retrieval.rerank import OnnxReranker

    def scores(query, texts):
        return list(range(len(texts)))

    hits = [SearchHit(Article('民法典', '民法典', n, str(n), str(n)), .02, 'bm25', {'fused': .02})
            for n in range(1, 51)]
    ranker = OnnxReranker(SimpleNamespace(score=scores), cfg)
    result = ranker.rerank('合同', hits, 50)
    assert [h.article.article_no for h in result[:6]] == list(range(6, 0, -1))
    assert result[6:] == hits[6:]
    assert all('rerank_raw' not in h.features for h in result[6:])
    assert ranker.rerank('合同', hits, 5) == result[:5]


def test_explicit_article_keeps_priority_when_reranker_disagrees(cfg, articles):
    from app.retrieval.rerank import OnnxReranker

    cfg.retrieval.vector_enabled = cfg.retrieval.rerank_enabled = False
    r = Retriever(cfg, articles)
    r.reranker = OnnxReranker(SimpleNamespace(score=lambda q, texts: [-9., 4., 1.]), cfg)
    hits = r.search('民法典第1条 借款合同 技术合同', top_k=3)
    assert hits[0].features['rerank_raw'] == -9.
    assert hits[0].article.id == articles[0].id
    assert hits[0].score == cfg.retrieval.article_boost
    assert max(hits, key=lambda h: h.score) is hits[0]


def test_expired_initialization_retries_next_request(cfg, articles, monkeypatch):
    from app import consultation
    from app.retrieval import onnx_local as local

    class Model:
        def score(self, query, texts):
            return list(range(len(texts)))

    monkeypatch.setattr(local, '_session', lambda *args: Model())
    monkeypatch.setattr(consultation, 'deadline', lambda: 1.)
    cfg.retrieval.vector_enabled = False
    r = Retriever(cfg, articles)
    assert r.health['rerank_reason'] == 'deadline_exceeded'
    monkeypatch.setattr(consultation, 'deadline', lambda: 0.)
    hits = r.search('合同', top_k=3)
    assert r.health['rerank_active'] and r.health['rerank_reason'] is None
    assert any('rerank_raw' in h.features for h in hits)


def test_session_wait_uses_request_budget_and_later_calls_recover(monkeypatch, tmp_path):
    import threading
    import time
    from app import consultation
    from app.retrieval import onnx_local as local

    ready, release = threading.Event(), threading.Event()
    marker = object()
    monkeypatch.setattr(local, '_session', lambda *args: marker)

    def hold():
        with local._lock:
            ready.set()
            release.wait(3)

    worker = threading.Thread(target=hold)
    worker.start()
    try:
        assert ready.wait(1)
        limit = time.time() + .05
        monkeypatch.setattr(consultation, 'deadline', lambda: limit)
        with pytest.raises(TimeoutError):
            local.session(tmp_path, local.RANK)
        assert time.time() < limit + 1
    finally:
        release.set()
        worker.join()
    with pytest.raises(TimeoutError):
        local.session(tmp_path, local.RANK)
    limit = 0
    assert local.session(tmp_path, local.RANK) is marker


def test_waiting_request_expires_before_first_inference(monkeypatch):
    import threading
    import time
    from app import consultation
    from app.retrieval import onnx_local as local

    ready, release = threading.Event(), threading.Event()

    def busy():
        with local._lock:
            ready.set()
            release.wait(3)

    t = threading.Thread(target=busy)
    t.start()
    try:
        assert ready.wait(1)
        monkeypatch.setattr(consultation, 'deadline', lambda: limit)
        limit = time.time() + .05
        model = object.__new__(local.Encoder)
        model.spec = local.EMBED
        with pytest.raises(TimeoutError):
            model.encode(['无预算时不推理'])
        assert time.time() < limit + 1
    finally:
        release.set()
        t.join()


def test_entrypoint_only_disables_vector_for_ingest(tmp_path):
    bash = shutil.which('bash')
    if not bash:
        pytest.skip('需要 Bash 运行容器入口')
    script = tmp_path / 'python'
    script.write_text('#!/bin/sh\nprintf "%s %s %s\\n" "$2" "$CIVIL_QA_VECTOR" "$CIVIL_QA_RERANK"\n', encoding='utf-8')
    script.chmod(0o755)
    env = dict(os.environ, APP_ROOT='.', PORT='8000', CIVIL_QA_RETRIEVAL_PROFILE='onnx',
               CIVIL_QA_VECTOR='1', CIVIL_QA_RERANK='1', BUILD_VECTORS='0')
    env.pop('NVIDIA_API_KEY', None)
    p = subprocess.run([bash, '-c', 'export PATH="$PWD:$PATH"; source "$1"', 'test',
                        (ROOT / 'deploy/docker-entrypoint.sh').as_posix()], cwd=tmp_path, env=env,
                       capture_output=True, encoding='utf-8', check=True)
    assert 'app.cli 0 1' in p.stdout
    assert 'uvicorn 1 1' in p.stdout
