"""评测 runner：一条命令跑完 100 题，产出可直接贴进论文的报告。

    python scripts/run_eval.py --set data/eval/case_testset_v1.jsonl --report md
    python scripts/run_eval.py --set data/eval/case_testset_v1.jsonl --limit 10 --mode fake
    python scripts/run_eval.py --set data/eval/case_testset_v1.jsonl --resume   # 断点续跑

设计要点
--------
1. **断点续跑**：100 题打真实模型要几十分钟，中途断掉就全废。
   `--resume` 从 `--out` 里已有结果跳过已完成的题（按 id 判断），
   每跑完一题就落盘一次，中断最多损失一题的成本。
2. **判定只走 app/judge.py**：与命令行、管理台、提示词验证共用同一套口径，
   避免「同一题在两个脚本里一个算对一个算错」。
3. **must_not 自检**：报告里显式打印 `must_not_kind` 与命中总数。
   若命中数为 0，报告会给出警告——那是「判定没生效」的典型信号，
   不是「题目全对」。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 评测必须可控：默认不写真实观测库（--obs 才开），否则跑批会把线上指标冲掉
os.environ.setdefault("CIVIL_QA_OBS", "0")


def _fmt(v, digits: int = 3) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def to_markdown(summary: dict, rows: list[dict], title: str) -> str:
    """生成论文可用的表格。数字全部来自 summary，不在这里重算。"""
    lines = [f"# {title}", ""]

    lines += [
        "## 总体指标",
        "",
        "| 指标 | 数值 | 说明 |",
        "|---|---|---|",
        f"| 题目数 | {summary.get('n')} | 应答题 {summary.get('n_answerable')} / 应拒答 {summary.get('n_refusable')} |",
        f"| 完成率 completion_rate | {_fmt(summary.get('completion_rate'))} | 通过验收并给出答案 |",
        f"| 综合正确率 overall_ok_rate | {_fmt(summary.get('overall_ok_rate'))} | 验收通过且未触碰负例、无内部话语 |",
        f"| 引用精确率 citation_precision | {_fmt(summary.get('citation_precision'))} | \\|预测∩gold\\| / \\|预测\\| |",
        f"| 引用召回率 citation_recall | {_fmt(summary.get('citation_recall'))} | \\|预测∩gold\\| / \\|gold\\| |",
        f"| 要点覆盖率 key_point_rate | {_fmt(summary.get('key_point_rate'))} | 按要点共现判定 |",
        f"| 拒答准确率 refusal_accuracy | {_fmt(summary.get('refusal_accuracy'))} | 应拒答题中正确拒答/降级 |",
        f"| 负例命中 must_not_hits | {summary.get('must_not_hits')} | 语义：{summary.get('must_not_kind')} |",
        f"| 内部话语泄漏率 meta_speech_rate | {_fmt(summary.get('meta_speech_rate'))} | 是否暴露编排内部状态 |",
        f"| 过度引用率 over_cite_rate | {_fmt(summary.get('over_cite_rate'))} | 引用数 > 3 |",
        f"| 平均轮次 | {_fmt(summary.get('avg_rounds'), 2)} | |",
        f"| 平均耗时 (s) | {_fmt(summary.get('avg_elapsed'), 2)} | |",
        f"| 平均 token | {summary.get('avg_tokens')} | |",
        f"| 异常题数 errors | {summary.get('errors')} | 单题崩溃（不中断整轮） |",
        "",
    ]

    # 这个警告是刻意的：must_not 恒为 0 是曾经真实发生过的静默失效
    if summary.get("must_not_hits") == 0 and summary.get("must_not_kind") == "text":
        lines += [
            "> **警告**：`must_not` 为自然语言语义，但本轮流命中数为 0。",
            "> 这通常意味着判定未生效，而不是「题目全对」。请先用负例原话自测。",
            "",
        ]

    by_cat = summary.get("by_category") or {}
    if by_cat:
        lines += [
            "## 分题型指标",
            "",
            "| 题型 | 题数 | 完成率 | 综合正确率 | 引用精确率 | 引用召回率 | 要点覆盖率 | 负例命中 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for cat, s in by_cat.items():
            lines.append(
                f"| {cat} | {s['n']} | {_fmt(s['pass_rate'])} | {_fmt(s['ok_rate'])} | "
                f"{_fmt(s['citation_precision'])} | {_fmt(s['citation_recall'])} | "
                f"{_fmt(s['key_point_rate'])} | {s['must_not_hit']} |"
            )
        lines.append("")

    failed = [r for r in rows if not r.get("ok")]
    if failed:
        lines += [
            f"## 未通过明细（{len(failed)} 题）",
            "",
            "| ID | 题型 | 状态 | 负例命中 | 缺失要点 |",
            "|---|---|---|---|---|",
        ]
        for r in failed[:50]:
            hits = "；".join(r.get("must_not_hit") or []) or "—"
            miss = "；".join(r.get("key_points_missing") or []) or "—"
            lines.append(f"| {r['id']} | {r['category']} | {r['status']} | {hits} | {miss} |")
        lines.append("")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="评测 runner（统一判定口径 + 断点续跑）")
    ap.add_argument("--set", default="data/eval/case_testset_v1.jsonl")
    ap.add_argument("--out", default="")
    ap.add_argument("--report", choices=["", "md", "json"], default="md")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--ids", default="")
    ap.add_argument("--mode", default="auto", help="auto=真实模型；fake 模式用于离线自检")
    ap.add_argument("--resume", action="store_true", help="跳过 out 文件里已完成的题")
    ap.add_argument("--obs", action="store_true", help="写入观测库（默认关闭，避免污染线上指标）")
    ap.add_argument("--date", default="")
    args = ap.parse_args(argv)

    if args.obs:
        os.environ.pop("CIVIL_QA_OBS", None)

    from app.config import load_config
    from app.eval import load_questions, run_eval

    items = load_questions(args.set)
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        items = [it for it in items if it.get("id") in want]
    if args.limit:
        items = items[: args.limit]
    if not items:
        print(f"[x] 评测集为空或路径不存在：{args.set}")
        return 2

    date = args.date or time.strftime("%Y-%m-%d")
    out = Path(args.out or f"reports/eval-{Path(args.set).stem}-{date}.json")

    done: dict[str, dict] = {}
    if args.resume and out.exists():
        try:
            prev = json.loads(out.read_text(encoding="utf-8"))
            done = {r["id"]: r for r in prev.get("rows", []) if r.get("id")}
            print(f"[i] 断点续跑：已有 {len(done)} 题结果")
        except Exception as e:  # noqa: BLE001
            print(f"[!] 旧结果读取失败（{e}），本次从头跑")

    cfg = load_config()
    t0 = time.time()

    def on_row(row: dict) -> None:
        done[row["id"]] = row
        # 每题落盘：中断最多损失一题成本
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = {"rows": list(done.values()), "summary": {"partial": True, "n": len(done)}}
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        mark = "OK " if row.get("ok") else "FAIL"
        print(
            f"  [{len(done)}/{len(items)}] {mark} {row['id']:<5} {row['status']:<9} "
            f"P={_fmt(row.get('precision'))} R={_fmt(row.get('recall'))} "
            f"kp={_fmt(row.get('key_point_rate'))} mn={len(row.get('must_not_hit') or [])}",
            flush=True,
        )

    # 断点续跑：只跑还没有结果的题
    todo = [it for it in items if it.get("id") not in done]
    if not todo:
        print("[i] 全部题目已有结果，直接出报告")
        result = {"rows": list(done.values()), "summary": {"partial": True}}
    else:
        print(f"[i] 待跑 {len(todo)} 题（共 {len(items)} 题），输出 {out}")
        result = run_eval(
            cfg,
            mode=args.mode,
            on_row=on_row,
            trace_dir="logs/eval",
            items=todo,
        )
        # run_eval 跑的是全量；续跑时以累积结果为准
        if args.resume:
            merged = {r["id"]: r for r in result["rows"]}
            merged.update(done)
            result["rows"] = [merged[k] for k in merged]

    summary = result.get("summary") or {}
    elapsed = round(time.time() - t0, 1)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps({"summary": summary, "rows": result["rows"]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\n[i] 结果：{out}（耗时 {elapsed}s）")

    if args.report == "md":
        md = out.with_suffix(".md")
        md.write_text(
            to_markdown(summary, result["rows"], f"评测报告 · {Path(args.set).name} · {date}"),
            encoding="utf-8",
        )
        print(f"[i] 报告：{md}")

    print("\n" + json.dumps({k: v for k, v in summary.items() if k != "by_category"},
                            ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
