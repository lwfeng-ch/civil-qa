"""单题探针：用真实 Engine 路径验证模型的限流/协议行为。

用法：
    python scripts/probe_eval20_one.py T12
产物：reports/eval20/probe_<id>.json（探针结果，不覆盖 group1.json）
"""

import json
import sys
import time

from app.config import load_config
from app.loop.driver import build_driver
from app.loop.engine import Engine
from app.retrieval.hybrid import Retriever

tid = sys.argv[1] if len(sys.argv) > 1 else "T12"

rows = {}
with open(r"data\eval\case_testset_v1.1.jsonl", encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if line:
            r = json.loads(line)
            rows[str(r["id"])] = r

q = rows[tid]["question"]
c = load_config()
retriever = Retriever(c)
driver = build_driver(c)
print("probe", tid, type(driver).__name__, getattr(c.llm, "model", None), flush=True)

t0 = time.time()
res = Engine(c, retriever=retriever, driver=driver).run(
    q, trace_dir=r"logs\eval20", trace_source="eval20-probe"
)
el = round(time.time() - t0, 1)
rec = dict(
    id=tid, model=getattr(c.llm, "model", None), question=q,
    status=res.status, gate=res.gate, gate_reason=res.gate_reason,
    rounds=res.rounds, tokens=res.tokens, elapsed_s=el, attempts=res.attempts,
    reason_code=res.reason_code, checks=res.checks,
    citations=[x.article_id for x in res.citations],
    citation_count=len(res.citations),
    trace_id=getattr(res, "trace_id", ""),
    answer=res.answer,
)
with open(fr"reports\eval20\probe_{tid}.json", "w", encoding="utf-8") as f:
    json.dump(rec, f, ensure_ascii=False, indent=1)

print(f"RESULT {tid} status={res.status} gate={res.gate!r} rounds={res.rounds} "
      f"tokens={res.tokens} cites={len(res.citations)} {el}s", flush=True)
print("ANSWER_HEAD", (res.answer or "")[:200].replace("\n", " "), flush=True)
