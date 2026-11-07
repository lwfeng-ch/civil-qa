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
   **容差必须真的参与比较**：早期实现算出 `_allowed_drop` 却只拼进提示语，
   floor 仍是 `base - 0.0`，掉 1 条就红，容差形同虚设。判定与人看的提示必须是同一个数。
   （这是本项目第三个「沉默失效」案例：不报错、数字看起来对，只是机制没生效。）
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

# 两种基线**分文件存放**，语义完全不同，不能混在一个文件里：
#   structural —— 离线脚本模型（CIVIL_QA_OFFLINE=1），守「接口/结构回归」，防崩溃与接口改动；
#   quality    —— 真实模型全量跑批，守「回答质量回退」。
# 早期实现是单文件 + `kind` 字段，`--approve` 会直接 write_text 覆盖——
# 于是「确认质量基线」会把结构基线冲掉，历史无法比对。分文件后互不影响。
BASELINE_PATHS = {
    "structural": ROOT / "data" / "eval" / "baseline.json",
    "quality": ROOT / "data" / "eval" / "baseline.quality.json",
}

# 允许掉的题数比例：100 题允许掉 2 条。用比例而非固定条数，换评测集大小时语义不变。
DROP_RATIO = 0.02
# 需要守的指标与各自的允许跌幅。
#
# `count_based=True` 表示该指标是「题目通过比例」，容差必须按题数折算
# （允许掉 allow 条 = allow/n 个百分点），否则会出现「文案写着允许掉 2 条、
# 实际掉 1 条就报警」的口径不一致——这正是本模块历史上出现过的寂静失效形态：
# `_allowed_drop()` 算出的 allow 只被打印进提示语，从未参与比较。
# `count_based=False` 表示该指标是「平均召回率」这类连续量，按绝对点位留余量。
#
# structural 基线（旧口径，向后兼容）：只守这三项，避免历史基线文件里没有新字段时误报。
GUARDED = {
    "completion_rate": {"slack": 0.0, "count_based": True},   # 只按题数容差掉几条
    "overall_ok_rate": {"slack": 0.0, "count_based": True},   # 同上：也是题目通过比例
    "citation_recall": {"slack": 0.05, "count_based": False}, # 召回对检索调参敏感，留 5 个点
}

# quality 基线：守「回答质量」的六项 + 一个上限项。
# 与 structural 的区别：多了 gold_cover_rate（依据引全）、over_cite_excess_rate（真罗列）、
# avg_tokens（成本上限）。这三项是 v5 实验引入的核心质量维度。
GUARDED_QUALITY = {
    "completion_rate": {"slack": 0.0, "count_based": True},
    "overall_ok_rate": {"slack": 0.0, "count_based": True},
    "refusal_accuracy": {"slack": 0.02, "count_based": False},
    "gold_cover_rate": {"slack": 0.02, "count_based": False},
    "over_cite_excess_rate": {"slack": 0.05, "count_based": False, "upper": True},
    "avg_tokens": {"slack": 1000, "count_based": False, "upper": True},
}


def _allowed_drop(n: int) -> int:
    return max(1, math.ceil(n * DROP_RATIO))


def evaluate_guard(info: dict, summary: dict, n: int, guarded: dict | None = None) -> list[str]:
    """比对基线并返回失败清单（空列表 = 通过）。

    `guarded` 缺省用 structural 的 `GUARDED`（向后兼容）；quality 基线传入
    `GUARDED_QUALITY`，多守 gold_cover / over_cite_excess / avg_tokens 三项。

    独立成函数是为了**能单测**：容差口径错了是这个模块最危险的失效形态——
    门禁永远绿、什么都不挡。历史上它就是因为 allow 只进提示语没进比较，
    「允许掉 2 条」的承诺其实从未生效。抽出来之后，不用起 Retriever
    也能验证「掉 1 条放过、掉 3 条报警」。
    """
    allow = _allowed_drop(int(info.get("n") or n))
    rules = guarded if guarded is not None else GUARDED
    failures: list[str] = []
    for metric, spec in rules.items():
        slack = spec["slack"]
        base_v = info.get(metric)
        cur_v = summary.get(metric)
        if base_v is None or cur_v is None:
            continue
        if spec.get("upper"):
            # 上限类指标（成本）：超过基线 + 容差就报警，方向与下限相反。
            # 典型：avg_tokens（v5 比 v3 贵 66%，必须有人盯着不许再涨）、
            # over_cite_excess_rate（真罗列比例）。
            ceiling = float(base_v) + slack
            if float(cur_v) > ceiling:
                failures.append(
                    f"{metric} {float(cur_v):.4f} > 基线 {float(base_v):.4f} + 余量 {slack:.4f}（上限类）"
                )
            continue
        floor = float(base_v) - slack
        # 题目比例类指标额外放宽 allow 条：100 题掉 2 条 = 0.02，
        # 这样「容差按题数算」才真的生效，而不是只写在提示语里。
        if spec.get("count_based") and n:
            floor -= allow / n
        if float(cur_v) < floor:
            failures.append(
                f"{metric} {float(cur_v):.4f} < 基线 {float(base_v):.4f} - 余量 {slack:.4f}"
                + (f" - 题数容差 {allow}/{n}={allow / n:.4f}" if spec.get("count_based") else "")
            )
    return failures


def _fail(msg: str) -> int:
    print(f"回归失败：{msg}")
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default=str(DEFAULT_SET))
    ap.add_argument("--baseline", default="", help="显式指定基线文件；缺省按 --kind 自动选（structural/quality 两个独立文件）")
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

    # 基线路径按 kind 自动选择**两个独立文件**（见 BASELINE_PATHS 注释）。
    # 显式 --baseline 优先，便于测试用临时文件。
    default_path = BASELINE_PATHS[args.kind]
    baseline_path = Path(args.baseline) if args.baseline else default_path
    rules = GUARDED_QUALITY if args.kind == "quality" else GUARDED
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
            **{k: summary.get(k) for k in rules},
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
                "质量基线见 baseline.quality.json（--kind quality）。"
            )
        else:
            payload["note"] = (
                "质量基线：真实模型全量跑批。overall_ok/refusal 分母排除待人工核题；"
                "over_cite 用 excess 口径（citations>gold+1 且未引全）。"
                "n_refusal_needs_review 只记录不设门禁。"
            )
            # 质量基线额外留档：评审/论文需要看到口径来源
            for extra in ("n_refusal_needs_review", "gold_hit_rate",
                          "citation_precision", "key_point_rate_in_passed", "avg_tokens"):
                if summary.get(extra) is not None:
                    payload.setdefault(extra, summary.get(extra))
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
    # 模板文件被直接当基线用时必须给出明确指引，而不是让空 approved_by 触发
    # 一条「先去 --approve」的通用提示——那会让人误以为 --approve 一下就行了。
    if info.get("_status") == "unfilled-template" or (info.get("kind") == "quality" and info.get("_do_not_approve_now")):
        return _fail(
            "这是未填写的质量基线模板，不能作为门禁基线使用。\n"
            f"  {info.get('_how_to_fill', '')}\n"
            "  前置条件：\n  " + "\n  ".join(info.get("_preconditions", []))
        )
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

    failures = evaluate_guard(info, summary, n, guarded=rules)

    if failures:
        return _fail("；".join(failures))

    kept_metrics = "、".join(
        k for k in rules
        if info.get(k) is not None and summary.get(k) is not None
    )
    print(
        f"通过：{n} 题全部指标在基线容差内"
        f"（确认人 {info['approved_by']}，{info['approved_at']}，"
        f"题目比例类允许掉 {allow} 条 = {allow / n:.4f}；守的指标：{kept_metrics}）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
