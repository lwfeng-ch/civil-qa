"""G1 跑批：T01/T05/T12/T22/T25/T34/T46 全流程实测。

产物：reports/eval20/group1.json
执行参数由环境变量注入（CIVIL_QA_API_STYLE=gemini / CIVIL_QA_MODEL=gemini-4-hydrogen /
CIVIL_QA_GEMINI_SCHEMA=0），本脚本不硬编码模型，避免与 app/config.py 口径漂移。
"""

import json
import os
import re
import time

from app.config import load_config
from app.loop.driver import build_driver
from app.loop.engine import Engine
from app.retrieval.hybrid import Retriever

IDS = ["T01", "T05", "T12", "T22", "T25", "T34", "T46"]
TESTSET = r"data\eval\case_testset_v1.1.jsonl"
OUT = r"reports\eval20\group1.json"

# 429 限流：退避 10s 重试一次，仍失败则记 infra_error 并继续下一题（不中断整批）
RETRY_BACKOFF_S = 10


def first_sentence(text: str, limit: int = 40) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t:
        return ""
    # 优先切在第一个中文句末标点
    m = re.search(r"[。！？；!?;]", t)
    if m:
        t = t[: m.start()]
    return t[:limit]


def is_rate_limit(exc: Exception) -> bool:
    s = f"{type(exc).__name__}: {exc}"
    return "429" in s or "RESOURCE_EXHAUSTED" in s or "rate limit" in s.lower()


def read_testset() -> dict:
    rows = {}
    with open(TESTSET, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            rows[str(r["id"])] = r
    return rows


def run_one(c: dict, retriever: Retriever, driver, tid: str, q: str) -> dict:
    t0 = time.time()
    try:
        res = Engine(c, retriever=retriever, driver=driver).run(
            q, trace_dir=r"logs\eval20", trace_source="eval20-g1"
        )
    except Exception as e:
        if is_rate_limit(e):
            print(f"  {tid} 命中 429，退避 {RETRY_BACKOFF_S}s 后重试一次 ...", flush=True)
            time.sleep(RETRY_BACKOFF_S)
            try:
                res = Engine(c, retriever=retriever, driver=driver).run(
                    q, trace_dir=r"logs\eval20", trace_source="eval20-g1"
                )
            except Exception as e2:
                return dict(id=tid, question=q, status="infra_error",
                            error=f"{type(e2).__name__}: {e2}",
                            rate_limited=True,
                            elapsed_s=round(time.time() - t0, 1))
        return dict(id=tid, question=q, status="infra_error",
                    error=f"{type(e).__name__}: {e}",
                    elapsed_s=round(time.time() - t0, 1))

    return dict(
        id=tid,
        question=q,
        status=res.status,
        gate=res.gate,
        gate_reason=res.gate_reason,
        rounds=res.rounds,
        tokens=res.tokens,
        elapsed_s=round(time.time() - t0, 1),
        engine_elapsed_s=res.elapsed_s,
        attempts=res.attempts,
        checks=res.checks,
        reason_code=res.reason_code,
        answer_class=res.answer_class,
        coverage=res.coverage,
        citations=[x.article_id for x in res.citations],
        citation_count=len(res.citations),
        evidence_count=len(res.evidence_ids or []),
        answer=res.answer,
        first_sentence=first_sentence(res.answer),
        trace_id=getattr(res, "trace_id", ""),
        trace_path=str(getattr(res, "trace_path", "")),
        session_id=getattr(res, "session_id", ""),
    )


def main() -> int:
    print("环境自检:", {
        "api_style": os.environ.get("CIVIL_QA_API_STYLE"),
        "model": os.environ.get("CIVIL_QA_MODEL"),
        "gemini_schema": os.environ.get("CIVIL_QA_GEMINI_SCHEMA"),
    }, flush=True)

    rows = read_testset()
    missing = [t for t in IDS if t not in rows]
    if missing:
        raise SystemExit(f"题集缺 id: {missing}")

    c = load_config()
    retriever = Retriever(c)  # 构造一次复用
    driver = build_driver(c)

    out = []
    for tid in IDS:
        q = rows[tid]["question"]
        print(f"[{tid}] {q[:30]} ...", flush=True)
        rec = run_one(c, retriever, driver, tid, q)
        out.append(rec)
        print(f"  {tid} {rec.get('status')} rounds={rec.get('rounds')} "
              f"tokens={rec.get('tokens')} {rec.get('elapsed_s')}s "
              f"cites={rec.get('citation_count')}", flush=True)

        # 每题落一次盘，防止批次中断丢已完成结果
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)

    print(f"\n完成 {len(out)}/{len(IDS)} 题 → {OUT}", flush=True)
    for rec in out:
        print(f"{rec['id']} | {rec.get('status')} | {rec.get('rounds')} | "
              f"{rec.get('tokens')} | {rec.get('elapsed_s')} | "
              f"{rec.get('citation_count')} | {rec.get('first_sentence', '')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
