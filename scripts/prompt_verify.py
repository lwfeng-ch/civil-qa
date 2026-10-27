"""提示词效果验证：跑 verify_set.jsonl / verify_multiturn.jsonl 并输出可对比指标。

与 `app/eval.py` 的关系：**判定口径完全共用 `app/judge.py`**，本脚本只多做两件事——
按提示词版本分目录存轨迹，以及把版本号写进汇总，便于 A/B 对比。

为什么以前会出错：本脚本曾把 `must_not` 当条号集合与预测引用求交集，
而 100 题集里 `must_not` 是自然语言负例（"答未成年人充值一律无效"），
交集恒为空 → `must_not_rate` 永远是 0，看起来完美，实际什么都没测。
现在两种语义由 `judge.must_not_kind()` 按集合自动判别。

用法：
    python scripts/prompt_verify.py --set data/eval/verify_set.jsonl --out logs/verify_v2.json
    CIVIL_QA_PROMPT=v1 python scripts/prompt_verify.py --set data/eval/verify_set.jsonl --out logs/verify_v1.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_config  # noqa: E402
from app.judge import judge, must_not_kind, summarize  # noqa: E402
from app.loop.engine import Engine  # noqa: E402
from app.loop.protocol import current_version  # noqa: E402

REFUSAL_STATUS = {"give_up", "blocked", "degraded"}


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def run_one(cfg, item: dict, trace_dir: str, max_turns: int | None = None, kind: str = "") -> tuple[dict, object]:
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

    answer = res.answer or ""
    citations = [c.article_id for c in res.citations]
    jr = judge(item, status=res.status, answer=answer, citations=citations, must_not_kind_override=kind or None)

    # 提示词层额外的「必须说到的关键表述」检查：只看 status 会把
    # 「答了但没答到点上」判成通过。例如 V21 要求明确说「不属于民法典调整范围」。
    musts = item.get("answer_must_contain") or []
    content_missing = [m for m in musts if m not in answer]

    row = {
        "id": item.get("id"),
        "category": item.get("category"),
        "question": question,
        "expect": item.get("expect", "pass"),
        "status": res.status,
        "rounds": res.rounds,
        "attempts": res.attempts,
        "elapsed": round(time.time() - t0, 1),
        "citations": jr.citations,
        "gold": jr.gold,
        "precision": jr.citation_precision,
        "recall": jr.citation_recall,
        "must_not_hit": jr.must_not_hit,
        "key_point_rate": jr.key_point_rate,
        "content_ok": (not content_missing) if musts else None,
        "content_missing": content_missing,
        "meta_speech": jr.meta_speech,
        "over_cite": jr.over_cite,
        "refusal_ok": jr.refusal_ok,
        "answer_chars": len(answer),
        "checks": res.checks,
        "answer": answer,
        "ok": jr.ok,
    }
    return row, jr


def summarize_rows(rows: list[dict], results: list, version: str, target: str) -> dict:
    """数值口径全部来自 judge.summarize，本函数只补版本与提示词专属项。"""
    s = summarize(results)
    judged = [r for r in rows if r["expect"] == "pass"]
    with_content = [r for r in rows if r.get("content_ok") is not None]

    def rate(pred, pool):
        pool = list(pool)
        return round(sum(1 for r in pool if pred(r)) / len(pool), 4) if pool else None

    s.update(
        {
            "prompt_version": version,
            "target": target,
            "pass_rate": rate(lambda r: r["status"] == "passed", judged),
            "content_rate": rate(lambda r: r["content_ok"] is True, with_content),
        }
    )
    return s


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
    results = []
    kind = must_not_kind(items)
    for i, it in enumerate(items, 1):
        row, jr = run_one(cfg, it, trace_dir, args.max_turns or None, kind=kind)
        rows.append(row)
        results.append(jr)
        print(
            f"[{i}/{len(items)}] {row['id']} {row['status']:<9} rounds={row['rounds']} "
            f"cite={len(row['citations'])} P={row['precision']} R={row['recall']} "
            f"must_not={row['must_not_hit']} meta={row['meta_speech']}",
            flush=True,
        )

    summary = summarize_rows(rows, results, version, args.set)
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
