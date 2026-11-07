"""检索指标的唯一口径：Recall@k / MRR@10 / gold 全覆盖率。

为什么单独一个模块
------------------
这个项目历史上吃过「两套口径互相不兼容」的亏（见 `app/judge.py` 模块注释）：
同一批题在两个脚本里一个算对、一个算错，报告数字就没人敢信。
检索侧同理——`scripts/retrieval_bench.py` 与消融脚本如果各算一遍 Recall，
两边的差异可能只是分母不同（refuse 题算不算、gold 重复怎么去重），
这种差异不会报错，只会让论文里的表对不上。

所以这里把口径**固化成一个函数**，所有地方都调它：

- `compute_metrics(hits_by_qid, gold_by_qid, categories)`，输入是纯数据（无需 retriever），
  便于单测、便于把历史结果重新算一遍（不用重跑网络）。
- refuse 类题没有 gold（本就该拒答），**不参与召回指标**，只单列题数，
  避免把「正确拒答」算成「召回失败」。
- Recall 按题平均（macro），不是把全部 gold 摊平做 micro：
  一道 4 个 gold 的题与一道 1 个 gold 的题权重相同，才对得起「按题看是否答得出来」。
"""
from __future__ import annotations

from collections import defaultdict
from typing import Iterable, Mapping, Sequence

DEFAULT_KS: tuple[int, ...] = (5, 10)
MRR_K = 10


def _gold_list(gold: Iterable[str]) -> list[str]:
    """gold ID 去重并保序：同一题里重复写两次不该把分母撑大。"""
    seen: set[str] = set()
    out: list[str] = []
    for g in gold or []:
        g = (g or "").strip()
        if g and g not in seen:
            seen.add(g)
            out.append(g)
    return out


def score_question(hits: Sequence[str], gold: Sequence[str], ks: Sequence[int] = DEFAULT_KS) -> dict:
    """单题指标。`hits` 是已排序的父条 ID（重复项按首次出现计名次）。"""
    gold = _gold_list(gold)
    ranks: dict[str, int] = {}
    for i, h in enumerate(hits, start=1):
        if h not in ranks:
            ranks[h] = i
    row: dict = {"gold_n": len(gold), "hit_ids": list(hits[: max(ks)] if ks else hits)}
    for k in ks:
        hit_n = sum(1 for g in gold if ranks.get(g, 10**9) <= k)
        row[f"recall@{k}"] = round(hit_n / len(gold), 4)
    best = min((ranks.get(g, 10**9) for g in gold), default=10**9)
    row[f"mrr@{MRR_K}"] = round(1.0 / best, 4) if best <= MRR_K else 0.0
    row[f"full_cover@{max(ks)}"] = 1 if all(ranks.get(g, 10**9) <= max(ks) for g in gold) else 0
    row["missed"] = [g for g in gold if ranks.get(g, 10**9) > max(ks)]
    return row


def _mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def aggregate(rows: Sequence[dict]) -> dict:
    """把单题行聚合成一张指标表。"""
    if not rows:
        return {"n": 0}
    out: dict = {"n": len(rows)}
    ks = sorted({int(k.split("@")[1]) for r in rows for k in r if k.startswith("recall@")})
    for k in ks:
        out[f"recall@{k}"] = _mean([r.get(f"recall@{k}", 0.0) for r in rows])
    out[f"mrr@{MRR_K}"] = _mean([r.get(f"mrr@{MRR_K}", 0.0) for r in rows])
    out[f"full_cover@{max(ks) if ks else MRR_K}"] = _mean(
        [r.get(f"full_cover@{max(ks) if ks else MRR_K}", 0) for r in rows]
    )
    return out


def compute_metrics(
    hits_by_qid: Mapping[str, Sequence[str]],
    gold_by_qid: Mapping[str, Sequence[str]],
    categories: Mapping[str, str] | None = None,
    ks: Sequence[int] = DEFAULT_KS,
) -> dict:
    """统一口径的检索指标。

    - `hits_by_qid`：qid -> 排好序的父条 ID 列表（子块必须回填父条后再传进来，
      否则这里会把 chunk_id 当条号比对，全线 0 分——这是最容易犯的接线错误）。
    - `gold_by_qid`：qid -> gold 父条 ID 列表。空 gold 视为 refuse 题，不参与召回。
    - `categories`：qid -> category，用于分组报表。
    """
    categories = categories or {}
    rows: list[dict] = []
    by_cat: dict[str, list[dict]] = defaultdict(list)
    skipped: list[str] = []

    for qid, gold in gold_by_qid.items():
        cat = categories.get(qid, "unknown")
        g = _gold_list(gold)
        if not g:
            # 拒答题：没有可召回的 gold，单列题数，不参与召回指标
            skipped.append(qid)
            continue
        row = score_question(list(hits_by_qid.get(qid) or []), g, ks)
        row["id"] = qid
        row["category"] = cat
        rows.append(row)
        by_cat[cat].append(row)

    summary: dict = {
        "n_total": len(gold_by_qid),
        "n_scored": len(rows),
        "n_refuse_skipped": len(skipped),
        "refuse_ids": skipped,
        "overall": aggregate(rows),
        "by_category": {cat: aggregate(rs) for cat, rs in sorted(by_cat.items())},
        # 明细行保留下来：按子集重算（subset_metrics）与逐题排障都靠它，
        # 不要为了报告瘦身在汇总处丢掉明细，否则「为什么这题没召回」无法复现。
        "rows": rows,
    }
    return summary


def subset_metrics(summary_rows: Sequence[dict], qids: Iterable[str], ks: Sequence[int] = DEFAULT_KS) -> dict:
    """按题号子集重算指标（消融里做「长条文题」分组时用）。

    传的是 `compute_metrics` 明细里的 rows，因此**口径不会二次漂移**。
    """
    wanted = set(qids)
    rows = [r for r in summary_rows if r.get("id") in wanted]
    return aggregate(rows)


def to_markdown_table(summaries: Mapping[str, dict], metric_keys: Sequence[str], title: str = "") -> list[str]:
    """把多组结果拼成一张 markdown 表（行=配置，列=指标）。"""
    lines: list[str] = []
    if title:
        lines += [f"### {title}", ""]
    head = "| 配置 | 题数 | " + " | ".join(metric_keys) + " |"
    sep = "|---|---|" + "|".join(["---"] * len(metric_keys)) + "|"
    lines += [head, sep]
    for name, s in summaries.items():
        overall = s.get("overall") or {}
        cells = [
            f"{overall.get(k, 0.0):.4f}" if isinstance(overall.get(k), float) else str(overall.get(k, "—"))
            for k in metric_keys
        ]
        lines.append(f"| {name} | {overall.get('n', 0)} | " + " | ".join(cells) + " |")
    lines.append("")
    return lines
