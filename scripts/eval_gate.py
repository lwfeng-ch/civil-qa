"""评测回归门禁：与人工确认过的基线比较，防止「改一个参数把通过率改没了」。

与旧版的区别（旧版的问题写在下面，避免有人改回去）
--------------------------------------------------
旧版用当前代码跑出的 `min(1.0, rate + 0.10)` 当基线，n=12，允许掉 2/12=0.167。
后果：基线是「当前水平的 107%」而非「合格线」，掉 1 条永远不报警，门禁等于没装。

新版做三件事：
1. **基线必须人工确认**：文件里要有 `approved_by` / `approved_at` / `n`，
   缺失即视为未确认，门禁直接失败并提示怎么确认。
   自动生成的基线只可能是「现状」，它挡不住任何回归。
2. **按题数容差**：允许掉 `max(1, ceil(n * 0.02))` 条。
   固定浮点容差在 n 变化时会失效（旧版掉 1 条在小样本上永远不触发）。
3. **多指标同时守**：completion_rate 之外还守 overall_ok_rate 与 citation_recall。
   只看完成率会漏掉「答完了但引用全错」——那正是本系统最该防的失败形态。

用法：
    python scripts/eval_gate.py                       # 跑默认 100 题集并比对基线
    python scripts/eval_gate.py --approve --by 刘伟峰  # 人工核对后写入基线
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 门禁必须离线、不写观测库：直接赋值而不是 setdefault，
# 避免外部环境残留 CIVIL_QA_OBS=1 时把评测 trace 写进真实观测库。
os.environ["CIVIL_QA_OFFLINE"] = "1"
os.environ["CIVIL_QA_OBS"] = "0"

from app.config import load_config  # noqa: E402
from app.eval import load_questions, run_eval  # noqa: E402

BASELINE = ROOT / "data" / "eval" / "baseline.json"
DEFAULT_SET = ROOT / "data" / "eval" / "case_testset_v1.jsonl"

# 允许掉的题数比例：100 题允许掉 2 条。用比例而非固定条数，换评测集大小时语义不变。
DROP_RATIO = 0.02
# 需要守的指标与各自的允许跌幅（绝对值）
GUARDED = {
    "completion_rate": 0.0,      # 完成率不许跌，只许按题数容差掉几条
    "overall_ok_rate": 0.02,     # 综合正确率留 2 个点余量（判定更严，波动更大）
    "citation_recall": 0.05,     # 召回对检索调参敏感，留 5 个点
}


def _allowed_drop(n: int) -> int:
    return max(1, math.ceil(n * DROP_RATIO))


def _fail(msg: str) -> int:
    print(f"回归失败：{msg}")
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default=str(DEFAULT_SET))
    ap.add_argument("--baseline", default=str(BASELINE))
    ap.add_argument("--approve", action="store_true", help="把本次结果写为基线（需配合 --by）")
    ap.add_argument("--by", default="", help="基线确认人")
    ap.add_argument("--mode", default="normal")
    ap.add_argument(
        "--kind",
        choices=["structural", "quality"],
        default="structural",
        help="structural=离线结构回归（防崩溃/防接口改动）；quality=真实模型质量基线",
    )
    args = ap.parse_args(argv)

    baseline_path = Path(args.baseline)
    items = load_questions(args.set)
    if not items:
        print(f"[x] 评测集为空：{args.set}")
        return 2

    summary = run_eval(load_config(), mode=args.mode, items=items, trace_dir="logs/eval_gate")["summary"]
    n = int(summary.get("n") or 0)
    print(
        f"本次：n={n} completion_rate={summary.get('completion_rate')} "
        f"overall_ok={summary.get('overall_ok_rate')} recall={summary.get('citation_recall')} "
        f"must_not_hits={summary.get('must_not_hits')}"
    )

    if args.approve:
        if not args.by:
            print("[x] --approve 必须配合 --by <确认人>：基线要有人为质量负责")
            return 2
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "approved_by": args.by,
            "approved_at": time.strftime("%Y-%m-%d"),
            "kind": args.kind,
            "set": Path(args.set).name,
            "n": n,
            **{k: summary.get(k) for k in GUARDED},
            # 明细留档：将来怀疑基线时能看到当时的关键判定量
            "must_not_hits": summary.get("must_not_hits"),
            "key_point_rate": summary.get("key_point_rate"),
        }
        if args.kind == "structural":
            # 离线基线只能防结构回归。不写清楚的话，后来的人会把它当质量结论引用，
            # 而 completion_rate=0.99 在离线假模型下毫无质量含义。
            payload["note"] = (
                "结构回归基线：由 CIVIL_QA_OFFLINE=1 的脚本模型跑出，"
                "只用于发现崩溃与接口改动，不代表真实回答质量。"
                "质量基线请用 --kind quality 跑真实模型后单独确认。"
            )
        baseline_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已写入基线 {baseline_path}（确认人 {args.by}，n={n}，类型 {args.kind}）")
        return 0

    if not baseline_path.exists():
        return _fail(
            f"基线文件不存在：{baseline_path}。\n"
            f"  先跑一次并人工核对结果，再执行：\n"
            f"  python scripts/eval_gate.py --approve --by <你的名字>"
        )

    info = json.loads(baseline_path.read_text(encoding="utf-8"))
    missing = [k for k in ("approved_by", "approved_at", "n") if not info.get(k)]
    if missing:
        return _fail(
            f"基线未经人工确认（缺 {missing}）。自动生成的基线等于「现状」，挡不住任何回归。\n"
            f"  核对后执行：python scripts/eval_gate.py --approve --by <你的名字>"
        )

    base_n = int(info["n"])
    allow = _allowed_drop(base_n)
    if base_n != n:
        # 题数变了，按题数容差已无意义：直接要求重新确认
        return _fail(
            f"基线题数 {base_n} 与本次 {n} 不一致。换了评测集必须重新确认基线：\n"
            f"  python scripts/eval_gate.py --approve --by <你的名字>"
        )

    failures = []
    for metric, slack in GUARDED.items():
        base_v = info.get(metric)
        cur_v = summary.get(metric)
        if base_v is None or cur_v is None:
            continue
        floor = float(base_v) - slack
        if float(cur_v) < floor:
            failures.append(
                f"{metric} {float(cur_v):.4f} < 基线 {float(base_v):.4f} - 余量 {slack:.2f}"
                + (f"（{n} 题中允许掉 {allow} 条）" if metric == "completion_rate" else "")
            )

    if failures:
        return _fail("；".join(failures))

    print(
        f"通过：{n} 题全部指标在基线容差内"
        f"（确认人 {info['approved_by']}，{info['approved_at']}，允许掉 {allow} 条）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
