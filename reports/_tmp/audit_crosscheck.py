"""一次性复核脚本 3：口径二义与分母陷阱的专项核对（P0-1 审计用）。

核对三件事：
1. §3.6.3 的「17 道 gold 全中」——分母是 74（ok=True）还是 100（n）？两组题号是否同一批？
2. 逐题证据：T46 / T05 / T04 的 gold、citations、key_point_rate、must_not_hit
3. `app/judge.py:447` 的 `by_category.ok_rate` 是否把 ok=None 当失败（分母陷阱）

只读 reports/*.json，不写生产文件，不调用模型。

运行：
  PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \
    D:/ProgramData/anaconda3/envs/civil-qa/python.exe reports/_tmp/audit_crosscheck.py
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JSONMODE = "reports/eval-2688-jsonmode-2026-11-15.json"
TRANSPORT = "reports/eval-2688-transport-2026-11-15.json"


def hit(r: dict) -> int:
    return len(set(r.get("citations") or []) & set(r.get("gold") or []))


def load(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def main() -> None:
    d = load(JSONMODE)
    rows, s = d["rows"], d["summary"]
    n = len(rows)
    passed = [r for r in rows if r["status"] == "passed"]

    # ---- 1. 「gold 全覆盖」的两种分母 ----
    cover_n = {
        r["id"] for r in passed
        if (r.get("gold") or []) and hit(r) == len(set(r["gold"]))
    }
    full_in_oktrue = {
        r["id"] for r in rows
        if r.get("ok") is True and (r.get("gold") or [])
        and hit(r) == len(set(r["gold"]))
    }
    print("[1] gold 全覆盖（passed 且 hit==|gold|）")
    print(f"    分母 n={n} 的集合：{len(cover_n)} 题")
    print(f"    分母 ok=True={sum(1 for r in rows if r.get('ok') is True)} 的集合：{len(full_in_oktrue)} 题")
    print(f"    两集合相同？ {cover_n == full_in_oktrue}")
    if cover_n != full_in_oktrue:
        print(f"    仅在 n 口径：{sorted(cover_n - full_in_oktrue)}")
        print(f"    仅在 ok 口径：{sorted(full_in_oktrue - cover_n)}")
    print(f"    gold_cover_rate(json) = {s.get('gold_cover_rate')}  → 分子 {len(cover_n)} / 分母 {n}")
    denom_passed_gold = [r for r in passed if (r.get("gold") or [])]
    print(
        f"    gold_cover_rate_in_passed = {s.get('gold_cover_rate_in_passed')} "
        f"→ 分子 {len(cover_n)} / 分母 {len(denom_passed_gold)}"
    )

    # ---- 2. 逐题证据 ----
    print("\n[2] 逐题证据（jsonmode 跑次，字段直接取自 json，未做任何推断）")
    for tid in ("T46", "T05", "T04", "T09", "T78", "T77"):
        r = next((x for x in rows if x["id"] == tid), None)
        if r is None:
            print(f"    {tid}: 该跑次无此题")
            continue
        print(
            f"    {tid}: status={r['status']} ok={r.get('ok')} "
            f"kpr={r.get('key_point_rate')} must_not={r.get('must_not_hit')}"
        )
        print(f"        gold={r.get('gold')}")
        print(f"        citations={r.get('citations')}")
        print(f"        hit={hit(r)}  len(gold)={len(set(r.get('gold') or []))}")

    # ---- 3. by_category.ok_rate 的分母陷阱 ----
    print("\n[3] by_category.ok_rate 复算（对照 app/judge.py:447）")
    by = s.get("by_category") or {}
    for cat, v in by.items():
        sub = [r for r in rows if (r.get("category") or "unknown") == cat]
        incl = sum(1 for r in sub if r.get("ok"))
        n_none = sum(1 for r in sub if r.get("ok") is None)
        excl_pool = [r for r in sub if r.get("ok") is not None]
        excl = sum(1 for r in excl_pool if r.get("ok") is True)
        print(
            f"    {cat:<10} sub={len(sub):<3} ok None={n_none:<2} "
            f"json ok_rate={v.get('ok_rate')} | 复算含None分母={incl}/{len(sub)}"
            f" | 剔除None={excl}/{len(excl_pool)}"
        )

    # ---- 4. 全局口径核对（分母写清） ----
    print("\n[4] 其它字段分母核对")
    print(f"    n={n}; n_passed={s.get('n_passed')}; n_answerable={s.get('n_answerable')}; n_refusable={s.get('n_refusable')}")
    print(f"    completion_rate={s.get('completion_rate')} = passed/n = {len(passed)}/{n}")
    print(f"    meta_speech_rate={s.get('meta_speech_rate')}; blocked_rate={s.get('blocked_rate')}")
    print(f"    refusal_accuracy={s.get('refusal_accuracy')}; n_refusal_needs_review={s.get('n_refusal_needs_review')}")
    ok_none = [r for r in rows if r.get("ok") is None]
    print(
        f"    ok=None 的题全部 answerable=False？ "
        f"{all(r.get('answerable') is False for r in ok_none)} （{len(ok_none)} 题）"
    )
    print(
        f"    ok=None 的题全部 status=passed？ "
        f"{all(r.get('status') == 'passed' for r in ok_none)}"
    )

    # ---- 5. transport 跑次同项对照 ----
    t = load(TRANSPORT)
    tr, ts = t["rows"], t["summary"]
    tp = [r for r in tr if r["status"] == "passed"]
    tcover = {r["id"] for r in tp if (r.get("gold") or []) and hit(r) == len(set(r["gold"]))}
    print("\n[5] transport 跑次对照")
    print(f"    n={len(tr)} passed={len(tp)} gold 全覆盖={len(tcover)} gold_cover_rate={ts.get('gold_cover_rate')}")
    print(f"    overall_ok_rate={ts.get('overall_ok_rate')} n_ok_needs_review={ts.get('n_ok_needs_review')}")
    print(f"    completion_rate={ts.get('completion_rate')}")


if __name__ == "__main__":
    main()
