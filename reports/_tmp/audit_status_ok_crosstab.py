"""一次性复核脚本：独立复算 status×ok 交叉表与关键口径（P0-1 审计用）。

用途：核对 docs/specs/2026-11-15-交接文档-收尾.md §3.6.1 的
69/7/1/10/8/1/3/1 与 overall_ok_rate 分母 93 是否成立。

只读 reports/*.json，不写任何生产文件；不调用模型、不跑评测。

运行：
  PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \
    D:/ProgramData/anaconda3/envs/civil-qa/python.exe reports/_tmp/audit_status_ok_crosstab.py
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILES = [
    "reports/eval-2688-jsonmode-2026-11-15.json",
    "reports/eval-2688-transport-2026-11-15.json",
]
ORDER = [
    ("passed", True), ("passed", None), ("passed", False),
    ("give_up", True), ("give_up", False),
    ("degraded", True), ("degraded", False),
    ("blocked", True), ("blocked", False),
]


def hit(r: dict) -> int:
    """与 scripts/run_eval.py 的 _hit 同口径：引用与 gold 的集合交集大小。"""
    return len(set(r.get("citations") or []) & set(r.get("gold") or []))


def main() -> None:
    for rel in FILES:
        p = ROOT / rel
        d = json.loads(p.read_text(encoding="utf-8"))
        rows = d["rows"]
        s = d["summary"]
        n = len(rows)
        print("=" * 72)
        print(rel)
        print("n =", n)

        c = Counter((r.get("status"), r.get("ok")) for r in rows)
        print("status x ok 交叉表（ok 保留 None / True / False 三态）")
        for st, ok in ORDER:
            k = c.get((st, ok), 0)
            if k or st == "passed":
                print(f"  {st:<9} {str(ok):<5} {k}")
        print("  合计", sum(c.values()))

        none_ids = [r["id"] for r in rows if r.get("ok") is None]
        print(f"ok=None 题数 = {len(none_ids)} -> {none_ids}")
        denom = [r for r in rows if r.get("ok") is not None]
        ok_true = sum(1 for r in denom if r.get("ok") is True)
        print(
            f"overall_ok_rate 复算 = {ok_true}/{len(denom)} = {ok_true / len(denom):.4f}"
            f" (json 内 {s.get('overall_ok_rate')})"
        )
        n_passed = sum(1 for r in rows if r["status"] == "passed")
        print(
            f"completion_rate 复算 = {n_passed}/{n} = {n_passed / n:.4f}"
            f" (json 内 {s.get('completion_rate')})"
        )

        f = [r for r in rows if r.get("ok") is False]
        print(f"ok=False 题数 = {len(f)} -> {[r['id'] for r in f]}")
        chk: Counter = Counter()
        for r in f:
            for x in (r.get("checks") or []):
                chk[x if x.startswith("gate:") else x] += 1
        print("  checks 分布:", dict(chk))

        ref = [r for r in rows if r.get("answerable") is False]
        print(
            f"answerable=False 题数 = {len(ref)}; "
            f"ok=True {sum(1 for r in ref if r.get('ok') is True)}, "
            f"ok=False {sum(1 for r in ref if r.get('ok') is False)}, "
            f"ok=None {sum(1 for r in ref if r.get('ok') is None)}"
        )
        print("  拒答题 status 分布:", dict(Counter(r["status"] for r in ref)))
        print(
            f"refusal_accuracy (json) = {s.get('refusal_accuracy')}, "
            f"n_refusal_needs_review = {s.get('n_refusal_needs_review')}"
        )

        passed = [r for r in rows if r["status"] == "passed"]
        hit_any = [r for r in passed if hit(r) > 0]
        cover = [
            r for r in passed
            if (r.get("gold") or []) and hit(r) == len(set(r["gold"]))
        ]
        print(
            f"gold_hit_rate 复算 = {len(hit_any)}/{n} = {len(hit_any) / n:.4f}"
            f" (json {s.get('gold_hit_rate')})"
        )
        print(
            f"gold_cover_rate 复算 = {len(cover)}/{n} = {len(cover) / n:.4f}"
            f" (json {s.get('gold_cover_rate')})"
        )

        kps = [r["key_point_rate"] for r in rows if r.get("key_point_rate") is not None]
        print(
            f"key_point_rate 复算均值 (分母={len(kps)}) = {sum(kps) / len(kps):.4f}"
            f" (json {s.get('key_point_rate')})"
        )
        pcs = [r["precision"] for r in rows if r.get("precision") is not None]
        rcs = [r["recall"] for r in rows if r.get("recall") is not None]
        print(
            f"citation_precision 复算均值 (分母={len(pcs)}) = {sum(pcs) / len(pcs):.4f}"
            f" (json {s.get('citation_precision')})"
        )
        print(
            f"citation_recall 复算均值 (分母={len(rcs)}) = {sum(rcs) / len(rcs):.4f}"
            f" (json {s.get('citation_recall')})"
        )
        print(
            f"json: n_answerable={s.get('n_answerable')} n_refusable={s.get('n_refusable')} "
            f"n_passed={s.get('n_passed')} n_with_gold={s.get('n_with_gold')}"
        )
        print()


if __name__ == "__main__":
    main()
