"""容器内的中文检索。只读本地文件，模型与索引由构建步骤准备。"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from .. import consultation


@dataclass(frozen=True)
class Model:
    name: str
    repo: str
    revision: str
    weights: str
    tokenizer: str
    limit: int


EMBED = Model(
    'embed', 'Xenova/bge-small-zh-v1.5', '75c43b069aac4d136ba6bc1122f995fedcfd2781',
    '15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc',
    '48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26', 512,
)
RANK = Model(
    'rank', 'kurolace/kurolace-reranker-tiny-zh-v1', 'f243d9b047af0a2fc88b69db9260237ddc04c7de',
    'cfb9a598cdf921019b8a49457b40d8f67b8ab46ec2ff7fa2bbc874c0ef2e9961',
    '52e31e57f204b144d83a69f4f28819c207c4e13882f410aadfec309271c16553', 128,
)
QUERY_PREFIX = '为这个句子生成表示以用于检索相关文章：'
DIM = 512
BATCH = 8
# 评测会创建独立 Retriever。共享只读会话，串行限制临时张量峰值。
_lock = threading.RLock()


def bundle_dir() -> Path:
    return Path(os.environ.get('CIVIL_QA_ONNX_DIR', '/opt/qa-retrieval'))


def digest(path: Path) -> str:
    with path.open('rb') as fp:
        return hashlib.file_digest(fp, 'sha256').hexdigest()


def _contract(articles) -> dict:
    if not articles or len({a.id for a in articles}) != len(articles):
        raise ValueError('空语料或条文编号重复')
    rows = [(a.id, a.text) for a in articles]
    return dict(rows=len(rows), corpus=hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest(),
                model=EMBED.repo, revision=EMBED.revision, weights=EMBED.weights, tokenizer=EMBED.tokenizer,
                encoding='raw-doc/cls/l2/v1', limit=EMBED.limit, query_prefix=QUERY_PREFIX, dimensions=DIM)


def _validate(matrix, n):
    if matrix.shape != (n, DIM) or matrix.dtype != np.float32 or not np.isfinite(matrix).all():
        raise ValueError('向量矩阵维度、类型或数值错误')
    if not np.allclose(np.linalg.norm(matrix, axis=1), 1., atol=1e-4):
        raise ValueError('向量未归一化')


def save_index(root: Path, articles, matrix) -> None:
    meta = _contract(articles)
    _validate(matrix, len(articles))
    path = root / 'vectors.npy'
    np.save(path, matrix, allow_pickle=False)
    meta['sha256'] = digest(path)
    (root / 'index.json').write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')


def load_index(root: Path, articles):
    path = root / 'vectors.npy'
    meta = json.loads((root / 'index.json').read_text(encoding='utf-8'))
    if meta != dict(_contract(articles), sha256=digest(path)):
        raise ValueError('预建向量与语料、模型或文件摘要不匹配')
    matrix = np.load(path, mmap_mode='r', allow_pickle=False)
    _validate(matrix, len(articles))
    return matrix


def _check_time():
    if consultation.expired():
        raise TimeoutError('检索请求预算已耗尽')


@contextmanager
def _slot():
    _check_time()
    timeout = consultation.bounded(threading.TIMEOUT_MAX) if consultation.deadline() else -1
    if not _lock.acquire(timeout=timeout):
        raise TimeoutError('等待本地模型超时')
    try:
        _check_time()
        yield
    finally:
        _lock.release()
    _check_time()


class Encoder:
    def __init__(self, root: Path, spec: Model):
        directory = root / spec.name
        weights = directory / 'onnx/model_quantized.onnx'
        tokenizer = directory / 'tokenizer.json'
        if digest(weights) != spec.weights or digest(tokenizer) != spec.tokenizer:
            raise ValueError('量化模型或分词器校验失败')
        import onnxruntime as ort
        from tokenizers import Tokenizer

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        opts.enable_mem_pattern = False
        self.session = ort.InferenceSession(str(weights), opts, providers=['CPUExecutionProvider'])
        self.tokenizer = Tokenizer.from_file(str(tokenizer))
        self.tokenizer.enable_truncation(max_length=spec.limit)
        self.tokenizer.enable_padding(pad_id=0, pad_token='[PAD]')
        self.spec = spec
        # 模型能打开并不代表可执行。仅在首次加载时预热一次。
        self.encode(['法条']) if spec == EMBED else self.score('租金', ['租赁合同'])

    def _infer(self, inputs):
        rows = []
        batch_size = 2 if self.spec == RANK else BATCH
        for start in range(0, len(inputs), batch_size):
            with _slot():
                batch = self.tokenizer.encode_batch(inputs[start:start + batch_size])
                feed = {key: np.asarray([getattr(row, attr) for row in batch], dtype=np.int64)
                        for key, attr in [('input_ids', 'ids'), ('attention_mask', 'attention_mask'),
                                          ('token_type_ids', 'type_ids')]}
                output = self.session.run(None, feed)[0]
                # 复制 CLS，避免全量建库时保留每个 token 的隐藏状态。
                rows.append(output[:, 0, :].copy() if self.spec == EMBED else output[:, 0].copy())
                del output
        result = np.concatenate(rows)
        if not np.isfinite(result).all():
            raise ValueError('模型返回非有限数值')
        return result

    def encode(self, texts):
        matrix = self._infer(texts)
        norm = np.linalg.norm(matrix, axis=1, keepdims=True)
        if matrix.shape != (len(texts), DIM) or (norm <= 0).any():
            raise ValueError('模型向量维度或模长错误')
        return matrix / norm

    def score(self, query, texts):
        return self._infer([(query, text) for text in texts])


@lru_cache(maxsize=2)
def _session(root, spec):
    return Encoder(root, spec)


def session(root, spec):
    # lru_cache 本身允许两个首次请求并发创建相同对象。
    with _slot():
        return _session(root, spec)


def build_index(root: Path, articles):
    # 按长度分组以减少批次 padding，再还原到原始语料顺序。
    order = sorted(range(len(articles)), key=lambda i: len(articles[i].text))
    matrix = session(root, EMBED).encode([articles[i].text for i in order])
    save_index(root, articles, matrix[np.argsort(order)])


def open_vector(articles):
    from .vector import VectorIndex

    root = bundle_dir()
    index = VectorIndex(EMBED.repo, backend='onnx')
    index.matrix = load_index(root, articles)
    index.doc_ids = [a.id for a in articles]
    index.encoder = session(root, EMBED)
    index.bundle_meta = json.loads((root / 'index.json').read_text(encoding='utf-8'))
    return index
