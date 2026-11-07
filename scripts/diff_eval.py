"""逐题对比两份评测结果：验证「修复是否生效」且「没破坏正常路径」。

为什么需要它
------------
冒烟验证（`--ids` 跑少数已知失败题）之后，真正要回答的不是「总分变没变」，而是：

  1. **这题修好了吗**（status：give_up → passed）
  2. **即使没修好，成本降了吗**（rounds / tokens：9 轮 4 万 token → 3 轮 1 万）——
     零引用类失败即使救不回，省 2/3 token 也是有效修复
  3. **对照题被伤到了吗**（原本 passed 的题不能变 failed）

单看 summary 的总分看不出这三件事：总数可能不变（修好 3 题的收益被改坏 3 题抵消），
而「谁被修好、谁被改坏」才是下一步的依据。

用法
----
    python scripts/diff_eval.py reports/eval-v5-full.json reports/eval-v6-smoke.json
    python scripts/diff_eval.py a.json b.json --only-failed-of a      # 只看 a 里失败的题
    python scripts/diff_eval.py a.json b.json --json reports/diff.json

输出
----
- 逐题表：id / 类别 / 状态变化 / 轮次变化 / token 变化 / 引用变化
- 三类汇总：修好（failed→passed）、改坏（passed→failed）、成本变化
- 一行「该不该进全量」的判据提示（不自动判决，只给数据）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _rows(d: dict) -> dict[str, dict]:
    return {str(r.get("id")): r for r in (d.get("rows") or []) if r.get("id")}


def _fmt_delta(a, b, digits: int = 0) -> str:
    """把 a→b 写成 `a→b (±d)`，便于一眼看出方向。"""
    if a is None or b is None:
        return "—"
    if isinstance(a, float) or isinstance(b, float):
        d = float(b) - float(a)
        return f"{a:.{digits}f}→{b:.{digits}f} ({d:+.{digits}f})"
    d = int(b) - int(a)
    return f"{a}→{b} ({d:+d})"


def compare(old_path: str, new_path: str, only_failed_of: str = "",
            history: list[str] | None = None) -> dict:
    old, new = _load(old_path), _load(new_path)
    orows, nrows = _rows(old), _rows(new)

    # 跨多份数据收集每题的状态序列，用于标出「不稳定题」。
    # 判据：同一题在历史数据里出现 >=2 种不同 status → unstable。
    # 为什么需要：实测 T08/T49/T63 在三次跑批里跑出三种状态，
    # 拿单题 status 做版本间归因会得出相反结论（我本人踩过：误判「v5 改坏 4 题」，
    # 其中 3 道在全量里其实 passed）。
    status_seq: dict[str, list[str]] = {}
    for hp in (history or []):
        try:
            hrows = _rows(_load(hp))
        except Exception:  # noqa: BLE001  历史文件读不到不影响主对比
            continue
        for i, r in hrows.items():
            status_seq.setdefault(i, []).append(str(r.get("status")))

    focus = set()
    if only_failed_of:
        src = orows if only_failed_of == "old" else nrows
        focus = {i for i, r in src.items() if r.get("status") != "passed"}
    ids = [i for i in orows if i in nrows]
    if focus:
        ids = [i for i in ids if i in focus]

    items: list[dict] = []
    for i in ids:
        a, b = orows[i], nrows[i]
        seq = status_seq.get(i) or []
        # 不稳定 = **历史数据里**出现过 >=2 种状态。
        # 注意不能把本次 old/new 的状态混进来：那样任何「failed→passed」都会被标成 unstable，
        # 而「变化」正是我们要检测的东西，不能自我否定。
        # 只有在有 --history 且历史本身出现分歧时，才说明这题的状态不可靠。
        unstable = len(set(seq)) >= 2
        items.append({
            "id": i,
            "category": b.get("category") or a.get("category"),
            "status": f"{a.get('status')}→{b.get('status')}",
            "fixed": a.get("status") != "passed" and b.get("status") == "passed",
            "broken": a.get("status") == "passed" and b.get("status") != "passed",
            "rounds": _fmt_delta(a.get("rounds"), b.get("rounds")),
            "rounds_delta": (b.get("rounds") or 0) - (a.get("rounds") or 0),
            "tokens": _fmt_delta(a.get("tokens"), b.get("tokens")),
            "tokens_delta": (b.get("tokens") or 0) - (a.get("tokens") or 0),
            "citations": _fmt_delta(len(a.get("citations") or []), len(b.get("citations") or [])),
            "checks": b.get("checks") or [],
            "status_history": seq,
            "unstable": unstable,
        })

    fixed = [x for x in items if x["fixed"]]
    broken = [x for x in items if x["broken"]]
    still_failed = [x for x in items if not x["fixed"] and not x["broken"]
                    and orows[x["id"]].get("status") != "passed"]
    unstable = [x for x in items if x["unstable"]]
    tok_before = sum((orows[i].get("tokens") or 0) for i in ids)
    tok_after = sum((nrows[i].get("tokens") or 0) for i in ids)

    return {
        "old": old_path,
        "new": new_path,
        "history": list(history or []),
        "n_compared": len(ids),
        # 主判据：修复是否生效、是否伤到正常题
        "n_fixed": len(fixed),
        "fixed_ids": [x["id"] for x in fixed],
        "n_broken": len(broken),
        "broken_ids": [x["id"] for x in broken],
        # 次判据：即使没修好，成本是否下降（零引用类失败常见）
        "n_still_failed": len(still_failed),
        "still_failed_ids": [x["id"] for x in still_failed],
        # 稳定性：这些题不得用于版本间归因
        "n_unstable": len(unstable),
        "unstable_ids": [x["id"] for x in unstable],
        "rounds_saved": sum(-x["rounds_delta"] for x in items if x["rounds_delta"] < 0),
        "tokens_before": tok_before,
        "tokens_after": tok_after,
        "tokens_saved": tok_before - tok_after,
        "tokens_saved_pct": round((tok_before - tok_after) / tok_before, 4) if tok_before else None,
        "items": items,
    }


def render(res: dict) -> str:
    L = []
    L.append(f"对比：{Path(res['old']).name}  →  {Path(res['new']).name}")
    L.append(f"共同题数：{res['n_compared']}")
    if res.get("history"):
        L.append(f"历史参照：{len(res['history'])} 份")
    L.append("")
    if res.get("n_unstable"):
        # 这条必须在开头就写：不稳定题不得用于版本归因
        L.append(
            f"> ⚠️ `unstable` 题 {res['n_unstable']} 道 {res['unstable_ids']}："
            "同一题在多次跑批间出现过 ≥2 种状态。**这些题只用于定位个案，不得用于版本间归因。**"
        )
        L.append("")
    L.append("## 逐题")
    L.append("")
    L.append("| ID | 类别 | 状态 | 轮次 | token | 引用 | 判定 | 稳定性 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for x in res["items"]:
        tag = "✅ 修好" if x["fixed"] else ("❌ 改坏" if x["broken"] else "—")
        stab = "unstable" if x["unstable"] else "stable"
        L.append(
            f"| {x['id']} | {x['category']} | {x['status']} | {x['rounds']} | "
            f"{x['tokens']} | {x['citations']} | {tag} | {stab} |"
        )
    L.append("")
    L.append("## 汇总")
    L.append("")
    L.append(f"- **修好**：{res['n_fixed']} 题 {res['fixed_ids'] or '—'}")
    L.append(f"- **改坏**：{res['n_broken']} 题 {res['broken_ids'] or '—'}  ← 必须为 0 才能继续")
    L.append(f"- 仍失败：{res['n_still_failed']} 题 {res['still_failed_ids'] or '—'}")
    if res.get("n_unstable"):
        L.append(
            f"- **不稳定题**：{res['n_unstable']} 题 {res['unstable_ids']}  "
            "← 这些题的「修好/改坏」不可信，不得用于版本归因"
        )
    # 成本行：上升时写「增加」，不要出现「省 -50,231」这种自相矛盾的话
    tb, ta = res["tokens_before"], res["tokens_after"]
    if res["tokens_saved"] >= 0:
        L.append(f"- 成本：token {tb:,} → {ta:,}（省 {res['tokens_saved']:,}，"
                 f"{res['tokens_saved_pct'] * 100:.1f}%）")
    else:
        L.append(f"- 成本：token {tb:,} → {ta:,}（**增加 {-res['tokens_saved']:,}，"
                 f"{-res['tokens_saved'] / tb * 100:.1f}%**）")
    L.append(f"- 轮次合计减少：{res['rounds_saved']}")
    L.append("")
    # 判据提示：不自动判决，只把「该看什么」写出来
    L.append("## 判据提示")
    L.append("")
    if res["n_broken"]:
        L.append(f"> ⚠️ 有 {res['n_broken']} 道原本 passed 的题变失败：**修复伤到了正常路径，不宜进全量。**")
    elif res["n_fixed"] > 0:
        L.append(f"> ✅ 修好 {res['n_fixed']} 题且未伤正常题，可考虑进全量。")
    elif res["tokens_saved"] > 0:
        L.append(
            f"> ℹ️ 未修好但成本降了 {res['tokens_saved']:,} token——"
            "若修复目标是「止血」（如答案指纹 doom 检测），这算有效。"
        )
    elif res["tokens_saved"] < 0:
        L.append(
            f"> ⚠️ 未修好且成本增加 {-res['tokens_saved']:,} token：修复既无效又更贵，应回退。"
        )
    else:
        L.append("> ⚠️ 既没修好也没降成本：修复未生效，先查改动是否真的加载了（mtime 早于进程启动）。")
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="逐题对比两份评测结果")
    ap.add_argument("old", help="旧结果 json")
    ap.add_argument("new", help="新结果 json")
    ap.add_argument("--only-failed-of", choices=["old", "new"], default="",
                    dest="only_failed_of",
                    help="只比较「该侧失败的题」，用于冒烟验证已知失败题")
    ap.add_argument("--json", default="", help="把对比明细写入该路径")
    ap.add_argument(
        "--history",
        default="",
        help="逗号分隔的历史结果文件；用于标出「多次跑批状态不一致」的不稳定题",
    )
    args = ap.parse_args(argv)

    for p in (args.old, args.new):
        if not Path(p).exists():
            print(f"[x] 文件不存在：{p}")
            return 2
    history = [x.strip() for x in args.history.split(",") if x.strip()]
    res = compare(args.old, args.new, args.only_failed_of, history)
    if not res["n_compared"]:
        print("[x] 两份结果没有共同题号，无法对比")
        return 2
    print(render(res))
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n[i] 明细：{args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
