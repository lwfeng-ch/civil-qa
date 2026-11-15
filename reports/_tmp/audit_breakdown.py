"""一次性复核脚本 2：§3.6.2 checks 构成、§3.6.3 引用分档、拒答题构成。

配合 audit_status_ok_crosstab.py 使用，只读 reports/*.json，不写生产文件。

运行：
  PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \\
    D:/ProgramData/anaconda3/envs/civil-qa/python.exe reports/_tmp/audit_breakdown.py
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


def hit(r: dict) -> int:
    return len(set(r.get("citations") or []) & set(r.get("gold") or []))


def main() -> None:
    for rel in FILES:
        d = json.loads((ROOT / rel).read_text(encoding="utf-8"))
        rows = d["rows"]
        print("=" * 72)
        print(rel)

        bad = [r for r in rows if r.get("ok") is False]
        print(f"\n[A] ok=False 共 {len(bad)} 题，逐题 checks：")
        for r in bad:
            print(
                f"  {r['id']:<4} {r['status']:<9}"
                f" must_not={r.get('must_not_hit')}"
                f" checks={r.get('checks')}"
            )
        rows_with = Counter()
        for r in bad:
            for c in {x.split(":")[0] if x.startswith("gate:") else x
                      for x in (r.get("checks") or [])}:
                key = next((x for x in (r.get("checks") or [])
                            if x == c or x.startswith(c + ":")), c)
                rows_with[key] += 1
        print("  [按题去重后各 check 命中题数]", dict(rows_with))

        fine = [r for r in rows if r.get("ok") is True]
        full = [r for r in fine if (r.get("gold") or []) and hit(r) == len(set(r["gold"]))]
        part = [r for r in fine
                if (r.get("gold") or []) and 0 < hit(r) < len(set(r["gold"]))]
        zero = [r for r in fine if (r.get("gold") or []) and hit(r) == 0]
        nog = [r for r in fine if not (r.get("gold") or [])]
        print(f"\n[B] ok=True 共 {len(fine)} 题，引用命中分档：")
        print(f"  gold 全中   {len(full)}")
        print(f"  部分命中   {len(part)}")
        print(f"  gold 一条未中 {len(zero)} -> {[r['id'] for r in zero]}")
        print(f"  无 gold    {len(nog)} -> {[r['id'] for r in nog]}")
        print(f"  分档合计 = {len(full) + len(part) + len(zero) + len(nog)}")

        ref = [r for r in rows if r.get("answerable") is False]
        print(f"\n[C] 拒答题 共 {len(ref)} 题：")
        for r in ref:
            print(
                f"  {r['id']:<4} status={r['status']:<9} ok={str(r.get('ok')):<5}"
                f" refusal_ok={str(r.get('refusal_ok')):<5}"
                f" cites={len(r.get('citations') or [])}"
                f" gold={len(r.get('gold') or [])}"
            )

        print("\n[D] 非 passed 但 ok=True 的题（正确拒答）：")
        for r in rows:
            if r.get("ok") is True and r.get("status") != "passed":
                print(f"  {r['id']} status={r['status']} checks={r.get('checks')}")

        print("\n[E] status 分布：", dict(Counter(r["status"] for r in rows)))
        print()


if __name__ == "__main__":
    main()
