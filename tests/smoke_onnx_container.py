"""在两次独立的无网络、无挂盘启动中验证本地检索。用法见部署说明。"""
from __future__ import annotations

import concurrent.futures
import hashlib
import http.cookiejar
import json
import math
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import urllib.request


QUERIES = (
    '房东不退押金怎么办？', '借款没有约定利息，还需要付利息吗？', '业主对共有部分有哪些权利？',
    '没有遗嘱，谁能继承遗产？', '离婚时夫妻共同财产怎么处理？', '出了交通事故谁负责赔偿？',
    '合同到期租客可以继续住吗？', '未成年人签合同有效吗？',
)


def probe():
    base = 'http://127.0.0.1:8000/api/'
    client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(path, data=None):
        payload = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(base + path, data=payload, headers={'Content-Type': 'application/json'})
        with client.open(req, timeout=40) as response:
            return json.load(response)

    start = time.monotonic()
    while True:
        try:
            ready = request('ready')
            break
        except OSError:
            if time.monotonic() - start > 180:
                raise
            time.sleep(1)
    cold = time.monotonic() - start
    health = ready['retrieval']
    assert ready['ok'] and ready['articles'] == 3154 and not ready['retrieval_degraded'], ready['retrieval_reasons']
    assert health['vector_active'] and health['rerank_active']
    assert health['vector_backend'] == health['rerank_backend'] == 'onnx'
    index = Path(os.environ['CIVIL_QA_ONNX_DIR']) / 'vectors.npy'
    with index.open('rb') as fp:
        digest = hashlib.file_digest(fp, 'sha256').hexdigest()
    assert health['index_meta']['sha256'] == digest
    request('auth/login', {'username': 'admin', 'password': os.environ['CIVIL_QA_ADMIN_PASSWORD']})

    def search(q):
        t = time.monotonic()
        hits = request('retrieval', {'query': q, 'top_k': 10})['hits']
        seconds = round(time.monotonic() - t, 3)
        assert any('vector_rank' in h['features'] for h in hits)
        applied = any(h['features'].get('rerank') is not None and math.isfinite(h['score']) for h in hits)
        assert applied or any(h['features'].get('rerank_skipped') == 'low_spread' for h in hits)
        return seconds, applied

    rows = [search(q) for q in QUERIES[:6]]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        rows.extend(pool.map(search, QUERIES[6:]))
    latencies = [s for s, _ in rows]
    assert any(ok for _, ok in rows)
    peak = int(Path('/sys/fs/cgroup/memory.peak').read_text())
    print(json.dumps(dict(index=digest, cold_s=round(cold, 2), vector=len(rows),
                          fused=sum(ok for _, ok in rows), seconds=latencies,
                          p95_s=sorted(latencies)[math.ceil(.95 * len(rows)) - 1],
                          peak_mib=round(peak / 2**20, 1))))


def check_image(image):
    docker = ['docker', 'run', '-d', '--network', 'none', '--cpus', '0.1', '--memory', '512m',
              '--memory-swap', '512m', '-e', 'CIVIL_QA_PROVIDER=fake', '-e', 'CIVIL_QA_OBS=1',
              '-e', 'CIVIL_QA_VECTOR=1', '-e', 'CIVIL_QA_RERANK=1', '-e', 'CIVIL_QA_ADMIN_PASSWORD', image]
    env = dict(os.environ, CIVIL_QA_ADMIN_PASSWORD=secrets.token_urlsafe(32))
    cid = subprocess.check_output(docker, env=env, text=True).strip()
    try:
        result = subprocess.run(['docker', 'exec', '-i', cid, 'python', '-I', '-X', 'utf8', '-', '--probe'],
                                input=Path(__file__).read_bytes(), stdout=subprocess.PIPE, timeout=550, check=True)
        row = json.loads(result.stdout)
        state = subprocess.check_output(['docker', 'inspect', '--format',
                                         '{{.State.Running}} {{.State.OOMKilled}} {{.RestartCount}}', cid],
                                        text=True).strip()
        print(row, 'running/oom/restarts', state, flush=True)
        assert state == 'true false 0'
        return row
    finally:
        subprocess.run(['docker', 'rm', '-f', cid], stdout=subprocess.DEVNULL, check=True)


if __name__ == '__main__':
    if sys.argv[1:] == ['--probe']:
        probe()
    else:
        first, second = [check_image(sys.argv[1]) for _ in range(2)]
        assert first['index'] == second['index']
        for sample in (first, second):
            assert sample['cold_s'] <= 180 and sample['peak_mib'] <= 512 and sample['p95_s'] <= 15
