"""对已跑出的评测结果做二次校验：`passed` 是否等于「答对」。

为什么需要这个脚本
------------------
验收层（`app/verify/verdict.py`）做的是**引用存在性与条号锚定**：
引用的条文必须在语料里真实存在、答案里有可锚定的条号。
它**不检查**：(a) 引用是否支撑结论、(b) 答案是否覆盖题目要点。

于是出现「`status=passed` 但 gold 覆盖率 0」这类情况——指标虚高。
本脚本把 `passed` 拆成三层，量化虚高幅度：

  第 1 层  passed        ：验收层放行（弱判据）
  第 2 层  passed+有gold  ：至少引用到一条 gold（中判据）
  第 3 层  passed+全覆盖  ：gold 全部被引用（强判据）

另外输出「引用精确率」与「引错条数」分布，用于判断「多引用」是合理补充还是乱引。

只读，不改任何生产代码。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# 本文件在 scripts/ 下，项目根是它的父目录（parents[1]）。
# 曾误写成 parents[2]，解析到 D:\work，导致用默认路径时找不到 reports/。
ROOT = Path(__file__).resolve().parents[1]


def load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str]) -> int:
    src = argv[0] if argv else str(ROOT / "reports" / "eval-strat24-2026-11-07.json")
    d = load(src)
    rows = d["rows"]

    print(f"数据源：{src}")
    print(f"题数：{len(rows)}")
    print()

    n = len(rows)
    passed = [r for r in rows if r["status"] == "passed"]

    l1 = len(passed)
    l2 = 0
    l3 = 0
    for r in passed:
        gold = set(r.get("gold") or [])
        cites = set(r.get("citations") or [])
        if not gold:
            continue
        hit = gold & cites
        if hit:
            l2 += 1
        if gold <= cites:
            l3 += 1

    print("=" * 72)
    print("【三层判据】")
    print(f"  第1层 passed（验收放行）        : {l1}/{n} = {l1 / n:.3f}")
    print(f"  第2层 passed 且至少引到1条gold   : {l2}/{n} = {l2 / n:.3f}")
    print(f"  第3层 passed 且gold全覆盖        : {l3}/{n} = {l3 / n:.3f}")
    print()

    print("=" * 72)
    print("【逐题：passed 但 gold 覆盖不全的题】")
    print(f"{'id':<6}{'cat':<12}{'status':<10}{'cit':<5}{'gold拷':<7}{'命中':<5}{'kp':<7}缺失条")
    bad = []
    for r in rows:
        gold = set(r.get("gold") or [])
        cites = set(r.get("citations") or [])
        if not gold:
            continue
        hit = gold & cites
        miss = gold - cites
        if r["status"] == "passed" and not (gold <= cites):
            bad.append(r)
        print(
            f"{r['id']:<6}{r['category']:<12}{r['status']:<10}"
            f"{len(cites):<5}{len(gold):<7}{len(hit):<5}{str(r.get('key_point_rate')):<7}"
            f"{(','.join(sorted(x.split('#')[-1] for x in miss))[:38] or '-')}"
        )

    print()
    print("=" * 72)
    print("【引用精确率分布】（citations ∩ gold / citations）")
    precs = []
    for r in rows:
        cites = set(r.get("citations") or [])
        gold = set(r.get("gold") or [])
        if cites and gold:
            precs.append(len(cites & gold) / len(cites))
    if precs:
        precs.sort()
        mid = precs[len(precs) // 2]
        print(f"  均值={sum(precs) / len(precs):.3f}  中位={mid:.3f}  n={len(precs)}")
        print(f"  精确率 0 的题（引用的全不是 gold）: {sum(1 for p in precs if p == 0)}")

    print()
    print("=" * 72)
    print("【passed 但 gold 零命中 —— 最需要人工复核的题】")
    for r in bad:
        cites = set(r.get("citations") or [])
        gold = set(r.get("gold") or [])
        print(f"  {r['id']} [{r['category']}] kp={r.get('key_point_rate')} "
              f"cit={len(cites)} gold={len(gold)}")
        print(f"    Q: {r['question'][:70]}")
        print(f"    A: {(r.get('answer') or '')[:150].replace(chr(10), ' ')}")
        print(f"    GOLD: {sorted(x.split('#')[-1] for x in gold)}")
        print(f"    CITED: {sorted(x.split('#')[-1] for x in cites)}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
