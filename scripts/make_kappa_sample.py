# -*- coding: utf-8 -*-
"""κ 校准抽样：从可评估池里**随机分层**抽 30 题，产出双人盲标模板。

为什么必须随机分层，不能挑题
----------------------------
上一轮（`conclusion-judge-final`）是**后验挑选**了已知缺陷题，只能证明「judge 有效」，
**不能当召回率**，更不能算 κ——缺陷题被人为放大，κ 会虚高，
这正是方案文档 P0-1 §4.5 里警告的循环论证。

为什么从「池」抽而不是从 100 题抽
--------------------------------
两类题必须排除，否则抽到了也标不出来：
1. `category=multi`（20 题）：`row.question` 是首轮、`row.answer` 是末轮、
   `gold.conclusion` 是两轮合并，三者不同源 → 无法判定（见 P0-1 实施报告 §3.4）。
2. `answerable=false`（refuse 类）：本身无标准答案，不进一致性判定。

分层维度：`category` × `level`（与项目 `docs/specs/分层抽样测试规范-2026-11-23.md` 一致）。
固定 `--seed` 保证可复现——**论文里必须写这个 seed**，否则样本不可复现。

用法
----
    PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \
      D:/ProgramData/anaconda3/envs/civil-qa/python.exe scripts/make_kappa_sample.py \
        --n 30 --seed 20261124 --out reports/kappa-sample-2026-11-24.json
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import eval_conclusion as ec  # noqa: E402


def eligible(row: dict) -> bool:
    """是否进入可评估池（口径见模块 docstring）。"""
    if str(row.get("category")) == "multi":
        return False
    if row.get("answerable") is False:
        return False
    if not (row.get("conclusion") or "").strip():
        return False
    return True


def stratified_pick(rows: list[dict], n: int, seed: int) -> list[dict]:
    """按 category × level 分层，按配额随机抽，余量按占比补。"""
    rng = random.Random(seed)
    buckets: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        buckets[(str(r.get("category")), str(r.get("level")))].append(r)

    total = len(rows)
    quota: dict[tuple[str, str], int] = {}
    for key, items in buckets.items():
        quota[key] = min(len(items), max(1, round(n * len(items) / total)))

    # 配额超出/不足时按「剩余容量」调整，保证总数等于 n 且不超桶容量
    keys = sorted(quota, key=lambda k: -len(buckets[k]))
    while sum(quota.values()) > n:
        moved = False
        for k in keys:
            if sum(quota.values()) <= n:
                break
            if quota[k] > 1:
                quota[k] -= 1
                moved = True
        if not moved:
            break
    while sum(quota.values()) < n:
        moved = False
        for k in keys:
            if quota[k] < len(buckets[k]):
                quota[k] += 1
                moved = True
                if sum(quota.values()) >= n:
                    break
        if not moved:
            break

    picked: list[dict] = []
    for k in keys:
        items = list(buckets[k])
        rng.shuffle(items)
        picked.extend(items[: quota[k]])
    # 若仍不足 n（池太小），从剩余里补
    if len(picked) < n:
        used = {r["id"] for r in picked}
        rest = [r for r in rows if r["id"] not in used]
        rng.shuffle(rest)
        picked.extend(rest[: n - len(picked)])
    picked.sort(key=lambda r: r["id"])
    return picked[:n]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testset", default="data/eval/case_testset_v1.1.jsonl")
    ap.add_argument("--eval", default="reports/eval-v5-default-full-2026-11-24.json")
    ap.add_argument("--judge", default="reports/conclusion-judge-final-2026-11-24.json")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=20261124)
    ap.add_argument("--out", default="reports/kappa-sample-2026-11-24.json")
    ap.add_argument("--blind-out", default="reports/盲标模板-2026-11-24.md")
    ap.add_argument("--include-judge", action="store_true",
                    help="在盲标模板里附上 judge 结果（**默认不附**，附了就不是盲标）")
    args = ap.parse_args()

    tests = [json.loads(l) for l in (ROOT / args.testset).read_text(encoding="utf-8").splitlines() if l.strip()]
    rows = {r["id"]: r for r in json.loads((ROOT / args.eval).read_text(encoding="utf-8")).get("rows", [])}
    jrows = {r["id"]: r for r in json.loads((ROOT / args.judge).read_text(encoding="utf-8")).get("rows", [])}

    pool = [t for t in tests if eligible(t)]
    picked = stratified_pick(pool, args.n, args.seed)

    out_rows = []
    for t in picked:
        tid = t["id"]
        r = rows.get(tid) or {}
        j = jrows.get(tid) or {}
        out_rows.append({
            "id": tid,
            "category": t.get("category"),
            "level": t.get("level"),
            "question": t.get("question"),
            "gold_conclusion": t.get("conclusion"),
            "answer_conclusion": ec.extract_conclusion(r.get("answer") or ""),
            "answer_basis": ec.extract_basis(r.get("answer") or "")[:800],
            "status": r.get("status"),
            # judge 结果单独存，盲标模板默认不展示
            "judge_verdict": j.get("verdict"),
            "judge_rule": j.get("rule"),
        })

    payload = {
        "meta": {
            "seed": args.seed,
            "n": len(out_rows),
            "pool_size": len(pool),
            "pool_note": (
                "池 = 题集排除 category=multi（问题/答案/gold 三元不同源）与 answerable=false 后剩余；"
                "分层维度 category × level。**论文必须写明 seed 与池口径**。"
            ),
            "strata": {
                f"{r['category']}/{r['level']}": sum(
                    1 for x in out_rows if x["category"] == r["category"] and x["level"] == r["level"]
                )
                for r in out_rows
            },
        },
        "rows": out_rows,
    }
    out_path = ROOT / args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- 双人盲标模板 ----
    lines = [
        "# 结论一致性 · 双人盲标模板",
        "",
        f"> 抽样：`{args.out}`（n={len(out_rows)}，seed={args.seed}，池 {len(pool)} 题，category×level 分层）",
        "> **盲标纪律**：标注者只看「问题 / 标准结论 / 答答案结论 / 答案依据」，",
        "> **不看 judge 结果**，也不互相商量。两人独立标完再算 κ。",
        "",
        "## 标签定义",
        "",
        "| 标签 | 含义 |",
        "|---|---|",
        "| `C` consistent | 结论方向、关键数值、适用主体与法律关系均与标准结论相容 |",
        "| `P` partial | 方向对但缺关键限定（漏上限步骤、漏举证责任、结论含糊） |",
        "| `X` contradict | 结论错误（C1 数值错 / C2 主体关系错配 / C3 法域错 / C4 定性反转） |",
        "",
        "## 逐题",
        "",
        "| # | 题 | 问题 | 标准结论 | 待评答案结论 | 标注者A | 标注者B |",
        "|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(out_rows, 1):
        def _c(s: str, n: int = 110) -> str:
            return (s or "").replace("|", "／").replace("\n", " ")[:n]
        lines.append(
            f"| {i} | {r['id']} | {_c(r['question'])} | {_c(r['gold_conclusion'])} | "
            f"{_c(r['answer_conclusion'])} |  |  |"
        )
    if args.include_judge:
        lines += ["", "## judge 结果（**仅供分歧复核，标注时不得查看**）", "",
                  "| 题 | judge | rule |", "|---|---|---|"]
        for r in out_rows:
            lines.append(f"| {r['id']} | {r['judge_verdict'] or '—'} | {r['judge_rule'] or '—'} |")

    blind_path = ROOT / args.blind_out
    blind_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"[i] 抽样已写入 {out_path}")
    print(f"[i] 盲标模板已写入 {blind_path}")
    print(f"[i] 池 {len(pool)} 题 → 抽 {len(out_rows)} 题（seed={args.seed}）")
    import collections
    print("[i] 分层分布：", dict(collections.Counter(f"{r['category']}/{r['level']}" for r in out_rows)))
    print("[i] 其中 judge 已判定的题:", sum(1 for r in out_rows if r["judge_verdict"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
