"""构建层不能发布截断的模型，也不能让 SQLite 或凭据混入镜像。"""
import hashlib

import pytest


def test_corrupt_download_retries_and_fails_closed(tmp_path, monkeypatch):
    from scripts import build_retrieval as build
    calls = []

    def fake_read(url):
        calls.append(url)
        return b'partial'

    monkeypatch.setattr(build, '_read', fake_read)
    monkeypatch.setattr(build.time, 'sleep', lambda *_: None)
    target = tmp_path / 'model.onnx'
    with pytest.raises(RuntimeError):
        build.fetch('unused', target, hashlib.sha256(b'complete').hexdigest())
    assert len(calls) == 3 and not target.exists()
    monkeypatch.setattr(build, '_read', lambda url: b'complete')
    build.fetch('unused', target, hashlib.sha256(b'complete').hexdigest())
    assert target.read_bytes() == b'complete'


def test_cold_start_materializes_only_public_sqlite(tmp_path):
    from app.config import Config
    from app.corpus.db import stats
    from app.corpus.parser import Article
    from scripts import prepare_corpus

    cfg = Config()
    cfg.corpus.index_dir = str(tmp_path)
    docs = [Article('民法典', '民法典', 1, '一', '民事合同纠纷')]
    prepare_corpus.save_lexical(cfg, docs)
    assert not cfg.db_path.exists()
    initial = {p: p.read_bytes() for p in (cfg.index_path, cfg.bm25_path)}
    prepare_corpus.create_database(cfg)
    assert stats(cfg.db_path)['total'] == 1
    assert all(p.read_bytes() == data for p, data in initial.items())
    with pytest.raises(FileExistsError):
        prepare_corpus.create_database(cfg)


def test_preparation_refuses_existing_data(tmp_path):
    from scripts import build_retrieval as build
    existing = tmp_path / 'vectors.npy'
    existing.write_bytes(b'existing index')
    with pytest.raises(FileExistsError):
        build.prepare(tmp_path)
    assert existing.read_bytes() == b'existing index'
