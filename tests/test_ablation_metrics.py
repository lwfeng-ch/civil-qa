"""消融指标口径的回归测试。

这个项目吃过「两套口径互相不兼容」的亏（见 `app/judge.py` 模块注释），
检索侧同理：`retrieval_bench.py` 与 `ablation_retrieval.py` 如果各算一遍 Recall，
差异可能只来自分母（拒答题算不算、gold 重复怎么去重），而这种差异不会报错，
只会让论文里的表对不上。

这里钉住三件事：
1. 指标口径：Recall 按题平均（macro）、refuse 题不计入、gold 去重；
2. 多次运行合并名次：**两次完全相同的运行，合并结果必须与单轮逐位一致**
   （否则「取均值」其实在改动排序，是隐蔽的造假）；
3. 同一父条的重复命中必须先按首次出现去重——否则重复项拿两份倒数名次权重，
   被自己的重影推上前列，凭空造出 MRR 升降。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ablation_retrieval import _dedupe_keep_order, merge_runs  # noqa: E402
from scripts.retrieval_metrics import compute_metrics, subset_metrics  # noqa: E402


def _items(specs):
    """specs: [(qid, category, [gold...])] -> 评测集形状，与 case_testset_v1.jsonl 同构。"""
    return [
        {"id": qid, "category": cat, "gold_articles": list(gold)}
        for qid, cat, gold in specs
    ]


# ---------------- 指标口径 ----------------


def test_recall_is_macro_average_over_questions():
    """两道题各 1 个 gold，一题命中一题没中 → Recall@10 = 0.5（按题平均）。"""
    items = _items([("Q1", "single", ["A"]), ("Q2", "single", ["B"])])
    hits = {"Q1": ["A"], "Q2": ["C"]}
    gold = {it["id"]: it["gold_articles"] for it in items}
    cats = {it["id"]: it["category"] for it in items}
    s = compute_metrics(hits, gold, cats)
    assert s["overall"]["recall@10"] == 0.5
    assert s["overall"]["n"] == 2


def test_refuse_questions_are_excluded_from_recall():
    """refuse 题没有 gold（本就该拒答），不能算成「召回失败」。"""
    items = _items([("Q1", "single", ["A"]), ("Q2", "refuse", [])])
    hits = {"Q1": ["A"], "Q2": []}
    gold = {it["id"]: it["gold_articles"] for it in items}
    cats = {it["id"]: it["category"] for it in items}
    s = compute_metrics(hits, gold, cats)
    assert s["n_scored"] == 1 and s["n_refuse_skipped"] == 1
    assert s["overall"]["recall@10"] == 1.0
    assert "refuse" not in s["by_category"]


def test_gold_duplicates_do_not_inflate_denominator():
    """同一题的 gold 里重复写两次，不应把分母撑大（否则 Recall 被压低）。"""
    items = _items([("Q1", "single", ["A", "A"])])
    s = compute_metrics({"Q1": ["A"]}, {i["id"]: i["gold_articles"] for i in items})
    assert s["overall"]["recall@10"] == 1.0


def test_mrr_uses_first_gold_hit():
    items = _items([("Q1", "single", ["X"])])
    s = compute_metrics({"Q1": ["A", "B", "X"]}, {i["id"]: i["gold_articles"] for i in items})
    assert s["overall"]["mrr@10"] == round(1 / 3, 4)


def test_full_cover_requires_all_gold_in_top10():
    items = _items([("Q1", "multi", ["X", "Y"]), ("Q2", "multi", ["Z", "W"])])
    hits = {"Q1": ["X", "Y"], "Q2": ["Z"]}
    s = compute_metrics(hits, {i["id"]: i["gold_articles"] for i in items})
    assert s["overall"]["full_cover@10"] == 0.5


def test_subset_metrics_reuses_same_rows():
    """子集指标必须从明细行重算，不能另起一套口径。"""
    items = _items([("Q1", "single", ["A"]), ("Q2", "multi", ["B"])])
    gold = {i["id"]: i["gold_articles"] for i in items}
    s = compute_metrics({"Q1": ["A"], "Q2": []}, gold)
    sub = subset_metrics(s["rows"], ["Q1"])
    assert sub["n"] == 1 and sub["recall@10"] == 1.0


# ---------------- 合并名次 ----------------


def test_dedupe_keeps_first_occurrence_order():
    assert _dedupe_keep_order(["a", "b", "a", "c", "b"]) == ["a", "b", "c"]


def test_identical_runs_merge_to_same_order():
    """两次运行完全相同 → 合并结果必须与单轮逐位一致。

    这是「取均值」的底线：如果合并会改动排序，那所谓的均值就掺了别的因素。
    曾经的实现踩过：命中列表里有重复父条时，倒数名次累加会把重复项顶到前面。
    """
    items = _items([("Q1", "single", ["C"]), ("Q2", "multi", ["X", "Y"])])
    run = {"Q1": ["A", "B", "C", "D"], "Q2": ["Y", "X", "Z"]}
    merged = merge_runs([run, dict(run)], items)
    single = compute_metrics(run, {i["id"]: i["gold_articles"] for i in items})
    assert merged["overall"] == single["overall"]


def test_duplicate_parent_hits_are_deduped_before_merge():
    """同一父条在结果里出现两次，不能拿两份倒数名次权重。

    实测量级：子块检索（R5）在 23/100 题上出现重复父条，
    若不先去重，重复项会被自己的重影推上前列，凭空改变 MRR。
    """
    items = _items([("Q1", "single", ["G"])])
    run = {"Q1": ["A", "A", "B", "G"]}  # A 重复
    merged = merge_runs([run, dict(run)], items)
    # 去重后名次为 A=1, B=2, G=3 → MRR = 1/3
    assert merged["overall"]["mrr@10"] == round(1 / 3, 4)
    assert merged["rows"][0]["hit_ids"] == ["A", "B", "G"]


def test_merge_combines_two_different_runs():
    """两轮不同时，两边都出现过的条目应排在只出现过一次的前面（倒数名次相加）。"""
    items = _items([("Q1", "single", ["G"])])
    r1 = {"Q1": ["A", "B"]}
    r2 = {"Q1": ["B", "A"]}
    merged = merge_runs([r1, r2], items)
    ids = merged["rows"][0]["hit_ids"]
    assert set(ids[:2]) == {"A", "B"}


def test_merge_handles_missing_question_gracefully():
    """某一轮缺题（异常中断）时，不能抛异常，按空列表处理。"""
    items = _items([("Q1", "single", ["A"]), ("Q2", "single", ["B"])])
    merged = merge_runs([{"Q1": ["A"]}], items)
    assert merged["n_scored"] == 2
    assert merged["overall"]["recall@10"] == 0.5
