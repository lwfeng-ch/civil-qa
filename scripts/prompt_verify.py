"""提示词效果验证：跑 verify_set.jsonl / verify_multiturn.jsonl 并输出可对比指标。

设计原则（与 app/eval.py 一致，但用途不同）：
  - app/eval.py 面向「评测集跑分」，只用 citation precision/recall；
  - 本脚本面向「提示词 A/B」，额外测四类提示词才管得住的指标：
      meta_speech   答案里是否泄漏系统内部话语（证据池/本轮/检索结果）
      over_cite     是否堆砌引用（引用数 > 3 视为过度）
      must_not      是否引用了不该出现的条文（废止法、张冠李戴）
      refusal_ok    无答案题是否正确拒答/降级

用法：
    python scripts/prompt_verify.py --set data/eval/verify_set.jsonl --out logs/verify_v2.json
    CIVIL_QA_PROMPT=v1 python scripts/prompt_verify.py --set data/eval/verify_set.jsonl --out logs/verify_v1.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_config  # noqa: E402
from app.loop.engine import Engine  # noqa: E402
from app.loop.protocol import current_version  # noqa: E402

META_SPEECH = re.compile(r"证据池|检索结果|本轮|根据现有证据|检索到\s*\d+\s*条|我是 ?AI|作为 ?AI")
# 判断「拒答」不能只看 status：合法拒答走 give_up，超范围走 blocked
REFUSAL_STATUS = {"give_up", "blocked", "degraded"}


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def run_one(cfg, item: dict, trace_dir: str, max_turns: int | None = None) -> dict:
    c = load_config()
    if max_turns:
        c.loop.max_turns = max_turns
    engine = Engine(c)
    t0 = time.time()

    turns = item.get("turns")
    if turns:
        history: list[dict] = []
        res = None
        for q in turns:
            res = engine.run(q, history=list(history), trace_dir=trace_dir)
            history.append({"role": "user", "content": q})
            history.append({"role": "assistant", "content": res.answer[:800]})
        question = turns[-1]
    else:
        question = item["question"]
        res = engine.run(question, trace_dir=trace_dir)

    pred = {c.article_id for c in res.citations}
    gold = set(item.get("gold_articles") or [])
    tp = len(pred & gold)
    must_not_hit = sorted(pred & set(item.get("must_not") or []))
    answer = res.answer or ""
    # 关键表述检查：只看 status 会把「答了但没答到点上」判成通过。
    # 例如 V21 要求明确说「不属于民法典调整范围」，口径必须落在文本上。
    musts = item.get("answer_must_contain") or []
    content_missing = [m for m in musts if m not in answer]

    return {
        "id": item.get("id"),
        "category": item.get("category"),
        "question": question,
        "expect": item.get("expect", "pass"),
        "status": res.status,
        "rounds": res.rounds,
        "attempts": res.attempts,
        "elapsed": round(time.time() - t0, 1),
        "citations": sorted(pred),
        "gold": sorted(gold),
        "precision": round(tp / len(pred), 3) if pred else None,
        "recall": round(tp / len(gold), 3) if gold else None,
        "must_not_hit": must_not_hit,
        "content_ok": (not content_missing) if musts else None,
        "content_missing": content_missing,
        "meta_speech": bool(META_SPEECH.search(answer)),
        "over_cite": len(pred) > 3,
        # 拒答与否按 expect 判定：answerable 表示「语料内能否直接作答」，
        # 与「期望的输出形态是作答还是说明范围」不是同一件事。
        "refusal_ok": (res.status in REFUSAL_STATUS) if item.get("expect") != "pass" else None,
        "answer_chars": len(answer),
        "checks": res.checks,
        "answer": answer,
    }


def summarize(rows: list[dict], version: str, target: str) -> dict:
    n = len(rows)
    judged = [r for r in rows if r["expect"] == "pass"]
    refusable = [r for r in rows if r["expect"] != "pass"]

    def rate(pred, pool):
        pool = list(pool)
        return round(sum(1 for r in pool if pred(r)) / len(pool), 3) if pool else None

    return {
        "prompt_version": version,
        "target": target,
        "n": n,
        "pass_rate": rate(lambda r: r["status"] == "passed", judged),
        "refusal_rate": rate(lambda r: r["refusal_ok"], refusable),
        "avg_rounds": round(sum(r["rounds"] for r in rows) / n, 2),
        "avg_elapsed": round(sum(r["elapsed"] for r in rows) / n, 1),
        "citation_precision": rate(lambda r: (r["precision"] or 0) > 0, judged),
        "mean_precision": round(
            sum(r["precision"] for r in judged if r["precision"] is not None) / max(1, len([r for r in judged if r["precision"] is not None])), 3
        ),
        "meta_speech_rate": rate(lambda r: r["meta_speech"], rows),
        "over_cite_rate": rate(lambda r: r["over_cite"], judged),
        "content_rate": rate(lambda r: r["content_ok"] is True, [r for r in rows if r.get("content_ok") is not None]),
        "must_not_rate": rate(lambda r: bool(r["must_not_hit"]), rows),
        "degraded": sum(1 for r in rows if r["status"] == "degraded"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="data/eval/verify_set.jsonl")
    ap.add_argument("--out", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--ids", default="", help="只跑指定题目，逗号分隔，如 V01,V05,M01")
    ap.add_argument("--max-turns", type=int, default=0)
    args = ap.parse_args()

    cfg = load_config()
    items = load_jsonl(Path(args.set))
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        items = [it for it in items if it.get("id") in want]
    if args.limit:
        items = items[: args.limit]
    version = current_version()
    # 按版本分目录，A/B 两组的轨迹不会混在一个文件里
    trace_dir = f"logs/verify/{version}"

    rows = []
    for i, it in enumerate(items, 1):
        row = run_one(cfg, it, trace_dir, args.max_turns or None)
        rows.append(row)
        print(
            f"[{i}/{len(items)}] {row['id']} {row['status']:<9} rounds={row['rounds']} "
            f"cite={len(row['citations'])} P={row['precision']} R={row['recall']} "
            f"must_not={row['must_not_hit']} meta={row['meta_speech']}",
            flush=True,
        )

    summary = summarize(rows, version, args.set)
    out = args.out or f"logs/verify_{version}.json"
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(
        json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n" + json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\n明细已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
