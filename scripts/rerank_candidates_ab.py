"""候选池 A/B：rerank_candidates 30 vs 50（优化方案 F2）。

为什么需要这个脚本
------------------
`docs/specs/优化方案与优先级-2026-11-24.md` 的 F2 要把精排候选池从 30 提到 50，
判据是 R@10 ≥ 0.60。这个改动表面只动一个整数，实际上同时改了三处深度：
`app/retrieval/hybrid.py` 里 `pool = max(cap, top_k)`、`depth = pool * recall_depth`、
以及送进精排的条数。所以「加深候选池会不会更好」只能测，不能靠直觉。

`app/config.py` 里 30 这个默认值来自 2026-11-06 的 30 题实测拐点（20→30 有增益，
40/60 无增益），那是旧样本、旧口径。本脚本用**同一套指标与抽样口径**
（`scripts/retrieval_metrics.py` + `scripts/retrieval_bench.py`）在 v1.1 测试集上
把 30/50 两档重跑一遍，产出一张可贴进报告的对照表，而不是照抄旧数字。

口径与边界（比指标重要）
------------------------
- 只改内存里的 `cfg.retrieval.rerank_candidates`：不写回 config.yaml、不设环境变量、
  不留持久副作用；每个 cap 都重新 `load_config()`，两臂起点一致。
- 指标固定用 `compute_metrics` 的四键（recall@5 / recall@10 / mrr@10 / full_cover@10），
  top_k 固定 10 —— 与 F2 的 R@10 判据对齐，不另造指标。
- **离线降级时这份 A/B 不代表重排效果**：向量/精排没真正启用时，cap 只改变词法取数深度，
  两个 cap 的差异不能归因于「重排加深」。脚本遇到 disabled / missing_api_key /
  index_missing / init_failed 会打印 DEGRADED 与原因，绝不假装精排已启用，
  绝不推算、补写任何未实测的数字。
- 两臂指标若完全相同，脚本会写明「候选池未参与实际召回，本次 A/B 无信息量」，
  而不是「无副作用」——后者是更强的结论，这份数据支撑不起。

用法
----
    python scripts/rerank_candidates_ab.py --limit 24 --stratified
    python scripts/rerank_candidates_ab.py --limit 5 --repeats 1
    python scripts/rerank_candidates_ab.py --caps 30,50 --limit 24 --stratified --repeats 2
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 跑批不写观测库：会把线上指标冲掉（与 ablation_retrieval.py、retrieval_bench.py 一致）
os.environ.setdefault("CIVIL_QA_OBS", "0")

from app.config import load_config  # noqa: E402
from app.retrieval.hybrid import Retriever  # noqa: E402
from app.retrieval.understanding import analyze  # noqa: E402
from scripts.retrieval_bench import stratified_sample  # noqa: E402
from scripts.retrieval_metrics import compute_metrics, subset_metrics  # noqa: E402

METRIC_KEYS = ("recall@5", "recall@10", "mrr@10", "full_cover@10")
# 与 F2 判据（R@10 ≥ 0.60）对齐：取前 10 算指标，两臂都在同一个 top_k 下比
METRIC_TOP_K = 10

# 出现这些字样即认为「本该可用却不可用」。disabled 也算进来：
# 本脚本要回答的第一个问题就是「精排到底有没有参与」，配置性关闭同样让 A/B 失去意义。
DEGRADE_SIGNS = ("disabled", "missing_api_key", "index_missing", "init_failed",
                 "search_failed", "cooldown")
# 设计内跳过（判别力不足、候选太少），不算外部故障，也不让 A/B 作废
DESIGNED_SKIP_SIGNS = ("low_spread", "too_few_candidates")


# ---------------- 输入 ----------------


def load_items(path: Path, limit: int, stratified: bool, seed: int = 42) -> list[dict]:
    """读 jsonl 并按需抽样（抽样口径复用 retrieval_bench.stratified_sample）。"""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if stratified and limit:
        return stratified_sample(rows, limit, seed)
    if limit:
        return rows[:limit]
    return rows


def resolve_questions(explicit: str) -> Path:
    """定位测试集：显式路径不存在时退回 v1（v1.1 是当前主力，v1 是兜底）。"""
    p = Path(explicit)
    if not p.exists():
        p = ROOT / explicit
    if p.exists():
        return p
    fallback = ROOT / "data" / "eval" / "case_testset_v1.jsonl"
    if fallback.exists():
        print(f"[!] {explicit} 不存在，退回 {fallback}")
        return fallback
    return p  # 仍不存在：交给调用方报错，绝不用空集假装跑过


def parse_caps(raw: str) -> list[int]:
    """解析 --caps，升序去重（差值行固定取最小/最大 cap）。"""
    caps: list[int] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        cap = int(part)
        if cap <= 0:
            raise SystemExit(f"[x] --caps 里有非法值：{cap}")
        caps.append(cap)
    if not caps:
        raise SystemExit("[x] --caps 为空")
    return sorted(set(caps))


# ---------------- 降级判定 ----------------


def degrade_marks(health: dict | None) -> set[str]:
    """从检索层健康快照里挑出「本轮不可用」的原因（含配置性 disabled）。"""
    marks: set[str] = set()
    for layer in ("vector", "rerank"):
        reason = str((health or {}).get(f"{layer}_reason") or "")
        if not reason:
            continue
        low = reason.lower()
        if any(s in low for s in DESIGNED_SKIP_SIGNS):
            continue
        if any(s in low for s in DEGRADE_SIGNS):
            marks.add(f"{layer}:{reason}")
    return marks


# ---------------- 一次运行 + 多次取均值 ----------------


def _dedupe_keep_order(hits: list[str]) -> list[str]:
    """按首次出现去重并保序：重复父条不该拿双份权重。"""
    seen: set[str] = set()
    out: list[str] = []
    for aid in hits:
        if aid and aid not in seen:
            seen.add(aid)
            out.append(aid)
    return out


def merge_runs(runs: list[dict[str, list[str]]], qids: list[str]) -> dict[str, list[str]]:
    """多次运行合并名次（与 ablation_retrieval.merge_runs 同一做法）。

    对每题取各次命中列表的平均倒数名次（1/(60+rank)）再排序，
    而不是对指标数字做二次平均——后者语义不同，容易被问住。
    单次运行时结果必须与原始命中逐位一致。
    """
    merged: dict[str, list[str]] = {}
    for qid in qids:
        per_run = [_dedupe_keep_order(r.get(qid, [])) for r in runs]
        if len(per_run) == 1:
            merged[qid] = per_run[0]
            continue
        score: dict[str, float] = {}
        for hits in per_run:
            for i, aid in enumerate(hits, start=1):
                score[aid] = score.get(aid, 0.0) + 1.0 / (60 + i)
        merged[qid] = [aid for aid, _ in sorted(score.items(), key=lambda x: -x[1])]
    return merged


def run_cap(cap: int, items: list[dict], repeats: int) -> dict:
    """在内存里把候选池设为 cap，跑完全部题目并算指标。"""
    cfg = load_config()
    # 关键：只在内存里改。不写回 config.yaml、不 setattr 到模块级、不设环境变量。
    cfg.retrieval.rerank_candidates = int(cap)
    retriever = Retriever(cfg)

    qids = [it["id"] for it in items]
    runs: list[dict[str, list[str]]] = []
    elapsed: list[float] = []
    reasons: set[str] = set()
    health_last: dict = {}

    for _ in range(max(1, int(repeats))):
        run_hits: dict[str, list[str]] = {}
        for it in items:
            q = it.get("question") or ""
            # 必须显式 analyze + 传 intent：intent=None 时 _prior() 短路成 1.0，
            # 先验会静默失效，两臂差异就不可解释了（见 ablation_retrieval 注释）。
            intent = analyze(q)
            t0 = time.time()
            hits = retriever.search(
                q,
                top_k=METRIC_TOP_K,
                intent=intent,
                use_domain_prior=True,
                question=q,
            )
            elapsed.append((time.time() - t0) * 1000)
            run_hits[it["id"]] = [h.article.id for h in hits]
            health = getattr(retriever, "health", {}) or {}
            health_last = health
            reasons |= degrade_marks(health)
        runs.append(run_hits)

    merged = merge_runs(runs, qids)
    gold_by_qid = {it["id"]: list(it.get("gold_articles") or []) for it in items}
    categories = {it["id"]: it.get("category", "unknown") for it in items}
    metrics = compute_metrics(merged, gold_by_qid, categories)
    return {
        "cap": int(cap),
        "n_items": len(items),
        "n_scored": metrics.get("n_scored"),
        "n_refuse_skipped": metrics.get("n_refuse_skipped"),
        "overall": metrics.get("overall") or {},
        "by_category": metrics.get("by_category") or {},
        "rows": metrics.get("rows") or [],
        "avg_elapsed_ms": round(sum(elapsed) / len(elapsed), 1) if elapsed else 0.0,
        "degrade_reasons": sorted(reasons),
        "health": health_last,
    }


# ---------------- 报表 ----------------


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:.4f}"
    if v is None:
        return "—"
    return str(v)


def _metric_row(name: str, overall: dict, tail: str = "—") -> str:
    cells = " | ".join(_fmt(overall.get(k)) for k in METRIC_KEYS)
    return f"| {name} | {overall.get('n', 0)} | {cells} | {tail} |"


def markdown_table(results: list[dict]) -> list[str]:
    """行=cap，列=四键指标，最后一行是最大 cap 减最小 cap 的差值。"""
    lines = [
        "| 候选池 | 题数 | recall@5 | recall@10 | mrr@10 | full_cover@10 | 平均耗时(ms) |",
        "|---|---|---|---|---|---|---|",
    ]
    for res in results:
        lines.append(_metric_row(f"cap{res['cap']}", res["overall"], str(res["avg_elapsed_ms"])))
    if len(results) >= 2:
        lo, hi = results[0], results[-1]
        diffs: list[str] = []
        for k in METRIC_KEYS:
            a, b = lo["overall"].get(k), hi["overall"].get(k)
            diffs.append(f"{b - a:+.4f}" if isinstance(a, float) and isinstance(b, float) else "—")
        lines.append(f"| cap{hi['cap']}−cap{lo['cap']} | — | " + " | ".join(diffs) + " | — |")
    lines.append("")
    return lines


def metrics_signature(res: dict) -> tuple:
    """四项指标的四位小数签名，用于判断两臂是否逐位相同。"""
    return tuple(round(float(res["overall"].get(k) or 0.0), 4) for k in METRIC_KEYS)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="候选池 A/B：rerank_candidates 30 vs 50（F2）")
    ap.add_argument("--limit", type=int, default=24, help="题数上限（0=全量）")
    ap.add_argument("--stratified", action="store_true", help="按 category 分层抽样（配合 --limit）")
    ap.add_argument("--repeats", type=int, default=2, help="每个 cap 重复跑几轮，合并名次取均值")
    ap.add_argument("--caps", default="30,50", help='候选池档位，逗号分隔，默认 "30,50"')
    ap.add_argument("--questions", default="data/eval/case_testset_v1.1.jsonl",
                    help="测试集路径；不存在则退回 case_testset_v1.jsonl")
    ap.add_argument("--seed", type=int, default=42, help="分层抽样种子")
    ap.add_argument("--json", default="", help="覆盖 JSON 输出路径（默认 reports/rerank_candidates_ab-<日期>.json）")
    args = ap.parse_args(argv)

    caps = parse_caps(args.caps)
    qpath = resolve_questions(args.questions)
    if not qpath.exists():
        print(f"[x] 测试集不存在：{qpath}")
        return 2

    items = load_items(qpath, args.limit, args.stratified, args.seed)
    if not items:
        print(f"[x] 抽样后题目为空：{qpath}")
        return 2
    n_with_gold = sum(1 for it in items if (it.get("gold_articles") or []))
    if n_with_gold == 0:
        print("[x] 抽样题目全部没有 gold_articles，无法计算召回指标")
        return 2

    print(f"[i] 测试集 {qpath}")
    print(f"[i] 题数 {len(items)}（含 gold {n_with_gold}，refuse 题不参与召回）"
          f"｜repeats={max(1, args.repeats)}｜top_k={METRIC_TOP_K}｜stratified={args.stratified}｜seed={args.seed}")
    print(f"[i] caps={caps}（只在内存里改 cfg.retrieval.rerank_candidates，不写回 config.yaml）")

    results: list[dict] = []
    for cap in caps:
        t0 = time.time()
        print(f"[i] 开始 cap{cap} ...", flush=True)
        res = run_cap(cap, items, args.repeats)
        res["wall_s"] = round(time.time() - t0, 1)
        results.append(res)
        print(f"[i] cap{cap} 完成 {res['wall_s']}s｜overall={json.dumps(res['overall'], ensure_ascii=False)}",
              flush=True)

    # 两臂参与打分的题号集合可能不同（refuse 题处理一致，但 gold 缺失的题会掉出），
    # 用 subset_metrics 在「共同题号子集」上重算一次，保证差值不被题号集合差异污染。
    scored_sets = [{r.get("id") for r in res["rows"]} for res in results]
    common: set[str] = set.intersection(*scored_sets) if scored_sets else set()
    same_sets = all(s == common for s in scored_sets)
    common_subset = {f"cap{res['cap']}": (res["overall"] if same_sets else subset_metrics(res["rows"], common))
                     for res in results}

    degrade_reasons = sorted({r for res in results for r in res["degrade_reasons"]})
    degraded = bool(degrade_reasons)
    identical = len({metrics_signature(res) for res in results}) == 1 and len(results) >= 2

    print()
    print("## 候选池 A/B（rerank_candidates，判据 R@10 ≥ 0.60）")
    print()
    for line in markdown_table(results):
        print(line)

    if not same_sets:
        print(f"[!] 两臂参与打分的题号集合不一致，另给共同子集（n={len(common)}）的指标：")
        print()
        print("| 候选池 | 题数 | " + " | ".join(METRIC_KEYS) + " |")
        print("|---|---|---" + "|---" * (len(METRIC_KEYS) - 1) + "|")
        for key, overall in common_subset.items():
            print(_metric_row(key, overall))
        print()
    else:
        print(f"[i] 两臂参与打分的题号集合完全一致（n={len(common)}），差值行可直接比较。")
        print()

    if degraded:
        print("DEGRADED：" + "，".join(degrade_reasons))
        print("本次 A/B 只覆盖降级链路，不能代表重排加深效果。")
        print("（两臂差异来自词法/融合取数深度，不能写成「候选池 30→50 的提升」。）")
    else:
        print("[i] 向量/精排均实际启用（健康快照中无 disabled/missing_api_key/index_missing/init_failed）。")

    if identical:
        print("注意：两臂四项指标完全相同 → 候选池未参与实际召回，本次 A/B 无信息量。")
        print("（这不能写成「无副作用」：只能说在这批题上 cap 没有改变任何排序。）")

    out = (Path(args.json) if args.json
           else ROOT / "reports" / f"rerank_candidates_ab-{datetime.now().strftime('%Y-%m-%d')}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "questions": str(qpath),
        "n_items": len(items),
        "n_with_gold": n_with_gold,
        "limit": args.limit,
        "stratified": args.stratified,
        "seed": args.seed,
        "repeats": max(1, args.repeats),
        "metric_top_k": METRIC_TOP_K,
        "caps": caps,
        "degraded": degraded,
        "degrade_reasons": degrade_reasons,
        "identical_metrics": identical,
        "same_scored_qids": same_sets,
        "common_scored_qids": len(common),
        "common_subset_metrics": common_subset,
        "results": results,
        "notes": [
            "只改内存 cfg.retrieval.rerank_candidates，未修改 config.yaml",
            "指标口径来自 scripts/retrieval_metrics.py，抽样来自 scripts/retrieval_bench.py",
            "DEGRADED 时本表只覆盖降级链路，不能代表重排加深效果",
        ],
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[i] 原始结果已写入 {out}")
    return 1 if degraded else 0


if __name__ == "__main__":
    raise SystemExit(main())
