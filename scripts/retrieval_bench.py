"""检索层评测基线：只评「召回是否命中 gold」，不跑 LLM，秒级出结果。

为什么单独存在
--------------
评测跑批（run_eval.py）走完整问答链路，一次 100 题要几十分钟且烧额度。
但「检索层改好没好」这件事根本不需要 LLM：只要 gold 条文有没有进前 k 名。

这个脚本就是那条快反馈回路：改一行检索代码，3 秒内知道 Recall 变了多少。
它也是 R1–R5 消融的**指标底座**（ablation_retrieval.py 复用它，避免两套口径）。

用法
----
    python scripts/retrieval_bench.py                      # 全量 100 题，当前配置
    python scripts/retrieval_bench.py --limit 30           # 分层抽样 30 题
    python scripts/retrieval_bench.py --no-rerank          # 关精排
    python scripts/retrieval_bench.py --no-vector          # 关向量
    python scripts/retrieval_bench.py --no-prior           # 关元数据先验
    python scripts/retrieval_bench.py --json reports/bench.json

指标口径
------------
- Recall@k     ：gold 条文中落入前 k 名的比例（按题平均）
- MRR@10       ：第一条 gold 命中名次的倒数（按题平均）
- gold 全覆盖率 ：一道题的所有 gold 都进前 10 的题目占比（严口径）
- 分 category  ：single / multi / cross / adversarial / refuse

注意：refuse 类题目没有可召回的 gold（本就该拒答），默认不参与召回指标，
只在报告里单列题数，避免把"正确拒答"算成"召回失败"。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 评测不写观测库、不出网做 LLM 调用（embed/rerank 仍需网络，但那是检索本体的依赖）
os.environ.setdefault("CIVIL_QA_OBS", "0")


def _gold_id(x: str) -> str:
    return (x or "").strip()


def load_items(path: str, limit: int = 0, stratified: bool = False, seed: int = 42) -> list[dict]:
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    if stratified and limit:
        rows = stratified_sample(rows, limit, seed)
    elif limit:
        rows = rows[:limit]
    return rows


def stratified_sample(
    rows: list[dict],
    n: int,
    seed: int = 42,
    dims: tuple[str, ...] = ("category",),
) -> list[dict]:
    """按 category 分层抽样：每类至少 2 题，余量按该类占比分配。

    直接 items[:n] 是错的——测试集按 category 顺序排列，
    前 48 题全是 single，切片等于只测了一个题型。
    """
    import random

    rng = random.Random(seed)
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_cat[r.get("category", "unknown")].append(r)

    total = len(rows)
    quota: dict[str, int] = {}
    for cat, items in by_cat.items():
        quota[cat] = min(len(items), max(2, round(n * len(items) / total)))

    # 配额超/欠 n 时做微调：按各类剩余容量增减。
    # 注意「每类至少 2 题」这一约束在 n < 类别数×2 时无法满足（例如 5 类时 n<10），
    # 此时必须放弃保底，否则扣减循环会在所有类都触底后空转——`quota[cat] > 2` 恒假，
    # 外层 `while sum > n` 永不收敛，函数永不返回。这是 eval-runner 实测复现的死循环。
    min_each = 2 if n >= len(by_cat) * 2 else 1
    while sum(quota.values()) > n:
        progressed = False
        for cat in sorted(quota, key=lambda c: -quota[c]):
            if sum(quota.values()) <= n:
                break
            if quota[cat] > min_each:
                quota[cat] -= 1
                progressed = True
        if not progressed:  # 兜底：所有类都已到下限仍超额，按占比硬裁到 n
            for cat in sorted(quota, key=lambda c: -quota[c]):
                if sum(quota.values()) <= n:
                    break
                quota[cat] = max(0, quota[cat] - 1)
    while sum(quota.values()) < n:
        added = False
        for cat in sorted(by_cat, key=lambda c: -(len(by_cat[c]) - quota[c])):
            if sum(quota.values()) >= n:
                break
            if quota[cat] < len(by_cat[cat]):
                quota[cat] += 1
                added = True
        if not added:
            break

    picked: list[dict] = []
    inner_key = dims[1] if len(dims) > 1 else ""
    for cat, items in by_cat.items():
        k = min(quota.get(cat, 0), len(items))
        if k >= len(items):
            picked.extend(items)
            continue
        if not inner_key:
            picked.extend(rng.sample(items, k))
            continue
        # 二维分层（2026-11-23 新增）：类内再按 dims[1]（通常 level）分配配额，
        # 每层至少 1 题，余量按占比。默认 dims 只有 category 时不走这里，
        # rng 调用序列与历史版本逐位一致（可复现性守卫）。
        groups: dict[str, list[dict]] = defaultdict(list)
        for r in items:
            groups[str(r.get(inner_key, "unknown"))].append(r)
        inner_total = len(items)
        if len(groups) > k:
            # 层数超过配额时不能「每层保底 1」——那样总数会超过 n
            # （实测 n=10/12 时返回 14 题）。按层大小降序取前 k 层，各 1 题，
            # 保证 sum == k；被略过的层是样本量最小的层，代表性损失最小。
            order = sorted(groups, key=lambda x: -len(groups[x]))
            inner_q: dict[str, int] = {lv: 1 for lv in order[:k]}
        else:
            inner_q = {
                lv: min(len(g), max(1, round(k * len(g) / inner_total)))
                for lv, g in groups.items()
            }
            while sum(inner_q.values()) > k:
                cand = [lv for lv in sorted(inner_q, key=lambda x: -inner_q[x]) if inner_q[lv] > 1]
                if not cand:
                    break
                inner_q[cand[0]] -= 1
            while sum(inner_q.values()) < k:
                cand = [
                    lv
                    for lv in sorted(groups, key=lambda x: -(len(groups[x]) - inner_q.get(x, 0)))
                    if inner_q.get(lv, 0) < len(groups[lv])
                ]
                if not cand:
                    break
                inner_q[cand[0]] = inner_q.get(cand[0], 0) + 1
        for lv, lq in inner_q.items():
            pool = groups[lv]
            picked.extend(rng.sample(pool, min(lq, len(pool))))

    # 按原顺序返回，便于 diff 与复现
    order = {id(r): i for i, r in enumerate(rows)}
    picked.sort(key=lambda r: order[id(r)])
    return picked


def evaluate(retriever, items: list[dict], ks: tuple[int, ...] = (5, 10), with_intent: bool = True) -> dict:
    """按题评测召回。

    **必须传 intent**：`Retriever._search` 里 `_prior()` 的第一句是
    `if art is None or intent is None or not enabled: return 1.0`，
    即 intent=None 时元数据先验恒为 1.0、等于完全关闭。
    线上链路（`app/loop/pipeline.py`）是 `search(q, top_k, intent=intent)`，
    本脚本早期漏传 intent，导致「先验永远不生效」却看不出来——
    用它调先验参数会得到一组恒等的数字（六档扫描结果全等就是这么来的）。
    """
    from app.retrieval.understanding import analyze

    per_row: list[dict] = []
    by_cat: dict[str, list[dict]] = defaultdict(list)

    for it in items:
        q = it.get("question") or ""
        gold = [_gold_id(g) for g in (it.get("gold_articles") or [])]
        cat = it.get("category", "unknown")

        # refuse 类没有可召回的 gold，单列不参与召回指标
        if not gold:
            by_cat[cat].append({"id": it.get("id"), "category": cat, "skipped": True})
            continue

        top = max(ks)
        intent = analyze(q) if with_intent else None
        t0 = time.time()
        hits = retriever.search(q, top_k=top, intent=intent)
        elapsed = round((time.time() - t0) * 1000, 1)

        ranks = {h.article.id: i + 1 for i, h in enumerate(hits)}
        row = {"id": it.get("id"), "category": cat, "elapsed_ms": elapsed, "gold_n": len(gold)}
        for k in ks:
            hit_n = sum(1 for g in gold if ranks.get(g, 10**9) <= k)
            row[f"recall@{k}"] = round(hit_n / len(gold), 4)
        best = min((ranks.get(g, 10**9) for g in gold), default=10**9)
        row["mrr@10"] = round(1.0 / best, 4) if best <= 10 else 0.0
        row["full_cover@10"] = 1 if all(ranks.get(g, 10**9) <= 10 for g in gold) else 0
        row["missed"] = [g for g in gold if ranks.get(g, 10**9) > max(ks)]
        per_row.append(row)
        by_cat[cat].append(row)

    scored = [r for r in per_row if "recall@10" in r]
    summary: dict = {"n_total": len(items), "n_scored": len(scored)}

    if scored:
        for k in ks:
            summary[f"recall@{k}"] = round(sum(r[f"recall@{k}"] for r in scored) / len(scored), 4)
        summary["mrr@10"] = round(sum(r["mrr@10"] for r in scored) / len(scored), 4)
        summary["full_cover@10"] = round(sum(r["full_cover@10"] for r in scored) / len(scored), 4)
        summary["avg_elapsed_ms"] = round(sum(r["elapsed_ms"] for r in scored) / len(scored), 1)

    cats = {}
    for cat, rs in sorted(by_cat.items()):
        s = [r for r in rs if "recall@10" in r]
        if not s:
            cats[cat] = {"n": len(rs), "note": "无可召回 gold（拒答题），不参与召回指标"}
            continue
        cats[cat] = {
            "n": len(s),
            "recall@5": round(sum(r["recall@5"] for r in s) / len(s), 4),
            "recall@10": round(sum(r["recall@10"] for r in s) / len(s), 4),
            "mrr@10": round(sum(r["mrr@10"] for r in s) / len(s), 4),
            "full_cover@10": round(sum(r["full_cover@10"] for r in s) / len(s), 4),
        }
    summary["by_category"] = cats
    summary["rows"] = per_row
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="检索层快评（不跑 LLM）")
    ap.add_argument("--set", default="data/eval/case_testset_v1.jsonl")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--stratified", action="store_true", help="按 category 分层抽样（配合 --limit）")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--json", default="", help="把明细写入该路径")
    ap.add_argument("--no-rerank", action="store_true")
    ap.add_argument("--no-vector", action="store_true")
    ap.add_argument("--no-prior", action="store_true")
    ap.add_argument("--no-intent", action="store_true", help="不传查询理解（复现历史错误口径，仅供对照）")
    ap.add_argument("--label", default="", help="本次实验标签，写进报告标题")
    args = ap.parse_args(argv)

    from app.config import load_config
    from app.retrieval.hybrid import Retriever

    cfg = load_config()
    if args.no_rerank:
        cfg.retrieval.rerank_enabled = False
    if args.no_vector:
        cfg.retrieval.vector_enabled = False

    items = load_items(args.set, args.limit, args.stratified, args.seed)
    if not items:
        print(f"[x] 评测集为空：{args.set}")
        return 2

    r = Retriever(cfg)
    # use_domain_prior 是 search 的参数，这里通过包装传进去。
    # **注意**：包装必须原样转发 intent，否则先验会在 _prior() 里被 `intent is None` 短路成 1.0。
    orig_search = r.search

    def search(q, top_k=None, intent=None, **kw):
        # `question` 必须透传**原始问题**：适用性重排信号（默认关）只在 `question` 非空时触发，
        # 而事实抽取（年龄→行为能力、主体身份）只能从原始问题抽。
        # 不传会让「开关打开」与「开关关闭」两臂数字**逐位相同**，表现为「信号无效"——
        # 那是假阴性，比不测更糟。生产链路由 `engine._search` 透传原始问题，这里与之一致。
        return orig_search(
            q,
            top_k=top_k,
            intent=intent,
            use_domain_prior=not args.no_prior,
            question=q,
        )

    r.search = search  # type: ignore[method-assign]

    summary = evaluate(r, items, with_intent=not args.no_intent)

    label = args.label or ("baseline" if not (args.no_rerank or args.no_vector or args.no_prior) else "variant")
    print(f"\n=== 检索层快评 · {label} ===")
    print(f"题目 {summary['n_total']} / 参与召回 {summary['n_scored']}")
    for k in ("recall@5", "recall@10", "mrr@10", "full_cover@10", "avg_elapsed_ms"):
        if k in summary:
            print(f"  {k:<14} {summary[k]}")
    print("\n分题型：")
    for cat, s in summary["by_category"].items():
        if "note" in s:
            print(f"  {cat:<12} n={s['n']}  {s['note']}")
        else:
            print(
                f"  {cat:<12} n={s['n']:<4} R@5={s['recall@5']:<7} R@10={s['recall@10']:<7} "
                f"MRR={s['mrr@10']:<7} cover@10={s['full_cover@10']}"
            )
    print(f"\n检索层健康: {json.dumps(r.health, ensure_ascii=False)}")

    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(
            json.dumps({"label": label, "config": {
                "rerank": not args.no_rerank, "vector": not args.no_vector, "prior": not args.no_prior,
            }, "summary": {k: v for k, v in summary.items() if k != "rows"},
               "rows": summary["rows"]}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[i] 明细已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
