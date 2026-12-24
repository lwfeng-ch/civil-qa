"""构建专用。权重只从固定版本读取，目标必须是全新的目录。"""
import argparse
import hashlib
import time
from pathlib import Path

import httpx

from app.config import ROOT, load_config
from app.corpus.parser import parse_corpus
from app.retrieval.onnx_local import EMBED, RANK, build_index, load_index, session


def _read(url: str) -> bytes:
    with httpx.stream('GET', url, follow_redirects=True, timeout=90) as response:
        response.raise_for_status()
        payload = bytearray()
        for chunk in response.iter_bytes():
            if len(payload) + len(chunk) > 26_000_000:
                raise ValueError('文件超过模型包上限')
            payload.extend(chunk)
        return bytes(payload)


def fetch(url: str, path: Path, sha256: str) -> None:
    for attempt in range(3):
        try:
            data = _read(url)
            if hashlib.sha256(data).hexdigest() != sha256:
                raise ValueError('SHA256 不匹配')
        except (ValueError, httpx.HTTPError) as exc:
            # 不记录重定向后的临时签名 URL。
            if attempt == 2:
                raise RuntimeError(f'{path.name} 下载或校验失败：{type(exc).__name__}') from None
            time.sleep(2 ** attempt)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return


def prepare(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=False)
    for spec in (EMBED, RANK):
        base = f'https://huggingface.co/{spec.repo}/resolve/{spec.revision}'
        for filename, expected in [('tokenizer.json', spec.tokenizer), ('onnx/model_quantized.onnx', spec.weights)]:
            fetch(f'{base}/{filename}?download=true', root / spec.name / filename, expected)
        print('Verified', spec.repo, spec.revision, flush=True)
    articles, _ = parse_corpus(load_config().corpus, ROOT)
    build_index(root, articles)
    matrix = load_index(root, articles)
    session(root, RANK)
    print('Offline retrieval ready:', matrix.shape, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    prepare(parser.parse_args().output)
