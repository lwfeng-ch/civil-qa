"""适用性重排 · 检索层三臂 flip 判定（只读 json，不调模型）。

按 `reports/预注册-检索层适用性重排-2026-11-15.md` 的判据实现，**不给第二种解释空间**：

  漏判/命中 题级 flip：miss->hit 与 hit->miss 两个计数，net = miss->hit - hit->miss
  观察到改善   ：net(A1 - A0a) > 0  且  net(A1 - A0a) > |net(A0b - A0a)|
  其余（含「没变差」）：未观察到改善

主指标 full_cover@10，辅指标 recall@10；**主辅方向相反时一律写「未观察到改善」**（预注册 §5）。

用法：
  python reports/_tmp/bench_app_flips.py
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARMS = {
    "A0a": ROOT / "reports/bench-app-A0a-2026-11-15.json",
    "A0b": ROOT / "reports/bench-app-A0b-2026-11-15.json",
    "A1": ROOT / "reports/bench-app-A1-2026-11-15.json",
}
#: 历史归档基线（二跳扩展前的 100 题检索层结果），用于复现性核对。
HISTORICAL = {"recall@5": 0.5994, "recall@10": 0.7169, "mrr@10": 0.7449, "full_cover@10": 0.4773}
METRICS = ("recall@5", "recall@10", "mrr@10", "full_cover@10")


def load(path: Path) -> dict | None:
    """读一臂，并把逐题 rows 归一进返回字典。

    **这里踩过一次坑，写下来防止复发**：`bench-app-*.json` 的逐题数据在**顶层**
    `rows`，不在 `summary.rows`（`summary` 只有 n_total / n_scored / 四个指标 /
    by_category）。早期版本读 `summary["rows"]` 得到空列表 → 三臂一律 0 翻转 →
    把「没数据」当成了「没变化」，产出一个看似确定的 `net=0`。
    两种落点都兼容，但**缺失时必须报错而不是静默返回空**。
    """
    if not path.exists():
        print(f"[!] 缺臂：{path.name} 不存在")
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    summary = dict(d.get("summary") or {})
    rows_list = d.get("rows") or summary.get("rows") or []
    if not rows_list:
        raise SystemExit(f"[x] {path.name} 里没有逐题 rows——拒绝用空数据下判定")
    summary["rows"] = rows_list
    return summary


def rows(summary: dict) -> dict[str, dict]:
    return {r.get("id"): r for r in (summary.get("rows") or []) if r.get("id")}


def metric_ok(row: dict, key: str) -> bool:
    """full_cover@10 为 1/0；recall@10 为比例，用 >0 判「有命中」。"""
    v = row.get(key)
    if v is None:
        return False
    return v >= 1 if key.startswith("full_cover") else v > 0


def flips(base: dict, other: dict, key: str) -> tuple[list[str], list[str], int]:
    ids = sorted(set(base) & set(other))
    gained = [i for i in ids if not metric_ok(base[i], key) and metric_ok(other[i], key)]
    lost = [i for i in ids if metric_ok(base[i], key) and not metric_ok(other[i], key)]
    return gained, lost, len(gained) - len(lost)


def main() -> int:
    sums = {name: load(p) for name, p in ARMS.items()}
    have = {k: v for k, v in sums.items() if v is not None}
    if "A0a" not in have:
        print("[x] A0a 缺失，无法判定")
        return 2

    print("=" * 66)
    print("复现性核对：A0a（开关关）vs 历史归档基线")
    print("=" * 66)
    a0a = have["A0a"]
    same = True
    for k, v in HISTORICAL.items():
        got = a0a.get(k)
        eq = got is not None and abs(float(got) - float(v)) < 1e-9
        same &= eq
        print(f"  {k:<14} A0a={got}  历史={v}  {'逐位相同' if eq else '不同'}")
    print(f"  => {'A0a 复现历史基线，接线未改变检索行为' if same else '与历史基线不一致，需先查原因再谈判定'}")

    print()
    for name in ("A0b", "A1"):
        if name not in have:
            print(f"[!] {name} 未落盘，判定不完整")

    base_rows = rows(a0a)
    print("=" * 66)
    print("样本一致性（预注册 §6-2：n_scored 与题号集必须相等）")
    print("=" * 66)
    n0 = a0a.get("n_scored")
    for name, s in have.items():
        n = s.get("n_scored")
        print(f"  {name}: n_scored={n} {'OK' if n == n0 else '✗ 与 A0a 不等 → 作废'}")

    verdict_rows: list[tuple[str, str, int, int, int, str]] = []
    for name in ("A0b", "A1"):
        s = have.get(name)
        if s is None:
            continue
        other_rows = rows(s)
        print()
        print("=" * 66)
        print(f"{name} vs A0a")
        print("=" * 66)
        for key in ("full_cover@10", "recall@10"):
            g, l, net = flips(base_rows, other_rows, key)
            print(f"  [{key}] miss->hit={len(g)} {g}")
            print(f"  [{key}] hit->miss={len(l)} {l}")
            print(f"  [{key}] net={net}")
            verdict_rows.append((name, key, len(g), len(l), net, ""))

    print()
    print("=" * 66)
    print("判定（预注册 §5）")
    print("=" * 66)
    nets = {(n, k): net for (n, k, _g, _l, net, _x) in verdict_rows}
    if "A1" not in have or "A0b" not in have:
        print("  [待定] 三臂未齐，不下判定")
        return 0

    for key in ("full_cover@10", "recall@10"):
        sig = nets.get(("A1", key), 0)
        noise = abs(nets.get(("A0b", key), 0))
        ok = sig > 0 and sig > noise
        print(
            f"  [{key}] net(A1-A0a)={sig}  噪声带|net(A0b-A0a)|={noise}  "
            f"=> {'观察到改善' if ok else '未观察到改善'}"
        )

    main_key, aux_key = "full_cover@10", "recall@10"
    main_ok = nets.get(("A1", main_key), 0) > 0 and nets.get(("A1", main_key), 0) > abs(
        nets.get(("A0b", main_key), 0)
    )
    aux_ok = nets.get(("A1", aux_key), 0) > 0 and nets.get(("A1", aux_key), 0) > abs(
        nets.get(("A0b", aux_key), 0)
    )
    print()
    if main_ok and aux_ok:
        print("  最终结论：观察到改善（主辅同向，且严格超出噪声带）")
    elif main_ok != aux_ok:
        print("  最终结论：未观察到改善（主辅方向相反，按预注册 §5 一律取其保守侧）")
    else:
        print("  最终结论：未观察到改善")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
