"""双模式对照实验：固定流水线 vs Agent Loop。

这是开题报告「实验研究法」承诺的第三条实验，也是论文回答
「为什么自研受控循环，而不是固定流水线 RAG」的唯一数据来源。

    python scripts/compare_modes.py                          # 默认 100 题集
    python scripts/compare_modes.py --stratified 24          # 分层抽样 24 题（每类都覆盖到）
    python scripts/compare_modes.py --limit 20 --mode fake   # 快速自检（按原顺序截断）
    python scripts/compare_modes.py --set data/eval/case_testset_v1.jsonl

`--limit` 与 `--stratified` 的区别（都踩过坑）
--------------------------------------------
题集是按 category 顺序排列的（前 48 题全是 single），`--limit 24` 只会跑 single，
对照实验里 cross / multi 一层都没覆盖——而「Loop 的收益集中在多步题」正是
这个实验要验证的结论。分层抽样实现复用 `scripts/run_eval.py` 的同一份代码，
避免两个脚本用两套配额规则、跑出两批不可比的题。

对照的公平性约束（写在代码里，避免日后被"优化"掉）
--------------------------------------------------
1. **两种模式共用同一个 Retriever 实例**。若各自建检索器，或一边开向量一边关，
   测出来的就是检索差异而不是编排差异。
2. **共用同一个 Verifier 与同一套验收规则**。流水线不能绕过条文锚定。
3. **共用同一份题集、同一个提示词版本、同一个驱动**。
4. 唯一的变量是编排结构：Loop 可多轮检索 + 门控 + 反馈重试；
   流水线单轮检索 + 至多一次重写。

指标与结论口径
--------------
报告不只打通过率。开题报告列了六项：完成率、引用正确率、条文幻觉率、
拒答准确率、平均耗时、平均 token 成本。前四项来自 `app/judge.py`，
后两项来自运行结果。**成本这一维必须报**：Loop 的收益如果只是"多花 3 倍 token
换来 2 个点的完成率"，那在论文里要如实说，这恰恰是架构取舍的证据。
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

# 对照实验必须可控：不写真实观测库，否则两轮跑批会把线上指标冲掉
os.environ.setdefault("CIVIL_QA_OBS", "0")

MODES = ("loop", "pipeline")


def _fmt(v, digits: int = 4) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def to_markdown(result: dict, n_items: int, date: str) -> str:
    loop = result.get("loop", {}).get("summary", {})
    pipe = result.get("pipeline", {}).get("summary", {})

    def row(label, key, digits=4, pct=False):
        a, b = loop.get(key), pipe.get(key)

        def fmt(v):
            if v is None:
                return "—"
            return f"{v * 100:.2f}%" if pct else _fmt(v, digits)

        delta = ""
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b:
            d = (a - b) / abs(b) * 100 if abs(b) > 1e-9 else None
            if d is not None:
                delta = f"{d:+.1f}%"
        return f"| {label} | {fmt(b)} | {fmt(a)} | {delta} |"

    # 自检模式的报告必须带醒目警告：它的结论方向是反的（见 to_markdown 上方说明）
    warn = ""
    if result.get("_selftest"):
        warn = (
            "> **本报告为离线自检产物，不可作为实验结论引用。**\n"
            "> 脚本模型每轮返回相同的检索计划，Loop 会正确判定 `no_progress` 并触发门控，\n"
            "> 而流水线没有门控、单轮即交卷，因此 Loop 必然全数降级。\n"
            "> 这个差异来自假模型的退化行为，不是编排结构的真实收益。\n"
            "> 论文数据必须用 `--mode normal` 打真实模型重跑。\n"
        )

    lines = [
        f"# 双模式对照实验报告（{date}）",
        "",
        warn,
        f"题集规模：{n_items} 题。两种模式共用同一 Retriever、同一 Verifier、同一提示词版本。",
        "",
    ]

    # 抽样口径写进报告：对照实验的题必须两种模式完全相同，
    # 而「24 题到底覆盖了哪几类」直接决定分题型结论能不能引用
    sampling = result.get("sampling") or {}
    if sampling:
        lines += [
            f"> 抽样口径：{sampling.get('how')}（n={sampling.get('n')}，seed={sampling.get('seed')}），"
            "两种模式跑的是同一批题。",
            f"> 覆盖情况：{sampling.get('coverage')}",
            "",
        ]

    # 检索口径与逐题健康：对照结论必须能自证「两种模式跑在同一套检索条件下」。
    # 若某个模式降级而另一个没有，差异就不是编排差异而是环境差异。
    top_k = loop.get("retrieval_top_k")
    if top_k:
        lines += [f"> 检索口径：候选池 `top_k={top_k}`（两种模式相同）。", ""]
    health_lines: list[str] = []
    for label, md_name in (("pipeline", "固定流水线"), ("loop", "Agent Loop")):
        cls = result.get(label, {}).get("summary", {}).get("retrieval_degrade") or {}
        if not cls:
            continue
        n, n_deg = cls.get("n_items", 0), cls.get("n_degraded_items", 0)
        ratio = cls.get("degraded_ratio", 0.0)
        health_lines.append(
            f"> 检索健康（{md_name}）：n_degraded_items = {n_deg} / {n}（ratio = {ratio * 100:.1f}%）"
            f"→ {cls.get('verdict')}"
        )
    if health_lines:
        lines += health_lines + [""]

    # 任一模式降级就整体不可用于论文结论：对照实验最怕「一边降级一边正常」
    deg_l = (result.get("loop", {}).get("summary", {}).get("retrieval_degrade") or {})
    deg_p = (result.get("pipeline", {}).get("summary", {}).get("retrieval_degrade") or {})
    if deg_l.get("degraded_ids") or deg_p.get("degraded_ids"):
        lines += [
            "> ⚠️ **本轮含检索降级题，对照结论不可用于论文结论**",
            f"> 降级题数：流水线 {len(deg_p.get('degraded_ids') or [])}、Loop {len(deg_l.get('degraded_ids') or [])}。",
            "> 两种模式必须在同一套检索条件下比较，否则差异会混入环境噪声。",
            "",
        ]

    lines += [
        "## 主表",
        "",
        "| 指标 | 固定流水线 | Agent Loop | 相对变化 |",
        "|---|---|---|---|",
        row("完成率 completion_rate", "completion_rate", pct=True),
        row("　└ 且≥1条gold gold_hit_rate", "gold_hit_rate", pct=True),
        row("　└ 且gold全覆盖 gold_cover_rate", "gold_cover_rate", pct=True),
        row("引用精确率 citation_precision", "citation_precision"),
        row("引用召回率 citation_recall", "citation_recall"),
        row("要点覆盖率 key_point_rate", "key_point_rate"),
        row("拒答准确率 refusal_accuracy", "refusal_accuracy", pct=True),
        row("负例命中数 must_not_hits", "must_not_hits", 0),
        row("平均轮次 avg_rounds", "avg_rounds", 2),
        row("平均耗时 (s) avg_elapsed", "avg_elapsed", 2),
        row("平均 token avg_tokens", "avg_tokens", 0),
        row("异常题数 errors", "errors", 0),
        "",
    ]

    # 成本-收益对比是这一节的结论落点，单独强调
    la, pa = loop.get("avg_tokens"), pipe.get("avg_tokens")
    le, pe = loop.get("avg_elapsed"), pipe.get("avg_elapsed")
    lc, pc = loop.get("completion_rate"), pipe.get("completion_rate")
    if la and pa:
        lines += [
            "## 成本与收益",
            "",
            f"- Token：Loop {la} vs 流水线 {pa}（**{la / pa:.2f}×**）",
        ]
    if le and pe:
        lines.append(f"- 耗时：Loop {le:.1f}s vs 流水线 {pe:.1f}s（**{le / pe:.2f}×**）")
    if lc is not None and pc is not None:
        lines.append(f"- 完成率：Loop {lc * 100:.2f}% vs 流水线 {pc * 100:.2f}%（**{(lc - pc) * 100:+.2f} 个百分点**）")
    lines += [
        "",
        "> 结论口径：若 Loop 的完成率提升不足以抵消其 token 与耗时成本，应在论文中如实说明，"
        "并据此讨论「循环在什么条件下值得」。这比单方面宣称 Loop 更优更有说服力。",
        "",
    ]

    # 分题型：差异通常集中在 cross / multi（多步推理需要多轮检索）
    bc_l = loop.get("by_category") or {}
    bc_p = pipe.get("by_category") or {}
    cats = [c for c in bc_l if c in bc_p]
    if cats:
        lines += [
            "## 分题型完成率",
            "",
            "| 题型 | 题数 | 流水线 | Loop | 差值 |",
            "|---|---|---|---|---|",
        ]
        for c in cats:
            a, b = bc_l[c], bc_p[c]
            pa_, pb_ = a.get("pass_rate"), b.get("pass_rate")
            diff = f"{(pa_ - pb_) * 100:+.2f}pp" if (pa_ is not None and pb_ is not None) else "—"
            lines.append(
                f"| {c} | {a.get('n')} | {_fmt(pb_, 4) if pb_ else '—'} | "
                f"{_fmt(pa_, 4) if pa_ else '—'} | {diff} |"
            )
        lines += [
            "",
            "> 预期差异集中在 cross（跨条）与 multi（多步）题：这两类需要多轮补充检索，"
            "流水线只有一次机会。若实测差距不在这两类上，说明差异另有来源，需复查。",
            "",
        ]

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="双模式对照实验")
    ap.add_argument("--set", default="data/eval/case_testset_v1.jsonl")
    ap.add_argument("--limit", type=int, default=0, help="按原顺序截断（会丢掉后面的题型，仅用于快速自检）")
    ap.add_argument(
        "--stratified",
        type=int,
        default=0,
        help="分层抽样 N 题（每类按比例配额、至少 2 题，与 run_eval.py 共用同一份实现）",
    )
    ap.add_argument("--seed", type=int, default=42, help="分层抽样随机种子")
    ap.add_argument("--ids", default="")
    ap.add_argument("--mode", default="normal", help="normal=真实模型；fake=离线自检（等价于脚本模型）")
    ap.add_argument("--out", default="")
    ap.add_argument("--date", default="")
    ap.add_argument(
        "--report",
        choices=["", "md"],
        default="md",
        help="与 run_eval.py 对齐：md=同时产出可贴进论文的表格；空=只写 json",
    )
    args = ap.parse_args(argv)

    from app.config import load_config
    from app.eval import load_questions, run_eval
    # 分层抽样必须与 run_eval.py 共用同一份实现：两套配额规则会让两次实验的题不可比
    from scripts.run_eval import (
        DEGRADED_RATIO_LIMIT,
        _add_quality_tiers,
        _classify_degrade,
        _retrieval_probe,
        _safe_health,
        format_coverage,
        make_health_capturing_factory,
        print_token_budget,
        stratify_indices,
    )

    items = load_questions(args.set)
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        items = [it for it in items if it.get("id") in want]
    if args.limit and args.stratified:
        print("[x] --limit 与 --stratified 语义不同，不能同时使用：请只保留 --stratified")
        return 2
    sampling: dict = {}
    if args.limit:
        items = items[: args.limit]
    elif args.stratified:
        picked = stratify_indices(items, args.stratified, seed=args.seed)
        sampling = {
            "how": "stratified",
            "n": len(picked),
            "seed": args.seed,
            "coverage": format_coverage(items, picked),
            "ids": [items[i].get("id", "") for i in picked],
        }
        print(f"[i] 分层抽样 n={args.stratified} seed={args.seed}：{sampling['coverage']}", flush=True)
        items = [items[i] for i in picked]
    if not items:
        print(f"[x] 评测集为空：{args.set}")
        return 2

    date = args.date or time.strftime("%Y-%m-%d")
    out = Path(args.out or f"reports/compare-{date}.json")

    cfg = load_config()
    if args.mode == "fake":
        # 脚本模型只用于验证「对照链路能跑通」，**不能用于产出论文结论**。
        # 原因：FakeDriver 每轮返回同样的 plan，Loop 会正确判定 no_progress 并触发门控，
        # 而流水线没有门控、单轮就交卷，于是 Loop 必然全崩、流水线必然全过。
        # 这个差异来自假模型的退化行为，不是编排结构的真实收益。
        cfg.llm.provider = "fake"
        cfg.llm.fake_mode = "normal"  # type: ignore[attr-defined]
        print(
            "[!] 离线自检模式：脚本模型不会真正检索-思考-作答，"
            "Loop 会因 no_progress 门控全数降级。结果**只能验证链路，不能作为实验结论**。"
        )
    # 关键：两种模式各跑一遍同一份 items，且都从同一个 cfg 出发
    result: dict = {}
    # 抽样口径随结果落盘：报告必须能自证「这 24 题是怎么来的」
    if sampling:
        result["sampling"] = sampling
    # 自检产物要在报告里自带警告，避免被误当作实验结论
    if args.mode == "fake":
        result["_selftest"] = True
    # 跑批前打印 token 预算：两种模式各跑一遍，成本要按「两遍」合计
    print_token_budget(cfg, len(items) * len(MODES), mode=args.mode)

    # 降级探测：对照实验对降级尤其敏感——两种模式必须跑在同一套检索条件下，
    # 否则测出来的差异会混入「一个模式恰好遇上网络抖动」这种无关变量。
    # 用逐题统计（不用起止快照）：health 的 vector_reason 有粘滞 bug，
    # 起止两次探测既可能漏检中途抖动、也可能被历史残留永久阻塞。
    print(
        "[i] 对照实验起始健康：degraded=%s vector_active=%s rerank_active=%s"
        % (
            _retrieval_probe(cfg).get("degraded"),
            _retrieval_probe(cfg).get("vector_active"),
            _retrieval_probe(cfg).get("rerank_active"),
        )
    )

    for label in MODES:
        print(f"\n=== 运行模式：{label}（{len(items)} 题）===", flush=True)
        t0 = time.time()
        # 逐题采集 health：Engine 每题新建，所以快照不会带上历史残留
        factory, engines = make_health_capturing_factory(cfg)
        per_item_health: list[dict] = []

        def _capture(row: dict, _engines=engines, _acc=per_item_health) -> None:
            _acc.append({"id": row.get("id"), "retrieval_health": _safe_health(_engines[-1])})

        res = run_eval(
            cfg,
            mode=label,
            items=items,
            trace_dir="logs/compare",
            stop_on_error=False,
            on_row=_capture,
            engine_factory=factory,
        )
        degrade = _classify_degrade(per_item_health)
        res["summary"]["retrieval_degrade"] = degrade
        res["summary"]["retrieval_top_k"] = int(getattr(getattr(cfg, "retrieval", None), "top_k", 0) or 0)
        # 三层质量判据：对照实验同样必须区分「流程完成」与「答靠依据」，
        # 否则会出现「Loop 完成率更高但 gold 覆盖更低」被误读成 Loop 更优。
        _add_quality_tiers(res["summary"], res["rows"])
        res["summary"]["wall_clock_s"] = round(time.time() - t0, 1)
        result[label] = res
        s = res["summary"]
        print(
            f"  n_degraded_items={degrade['n_degraded_items']}/{degrade['n_items']}"
            f"（{degrade['degraded_ratio'] * 100:.1f}%）→ {degrade['verdict']}"
        )
        if degrade["verdict"] == "blocked" and not args.allow_degraded:
            out.parent.mkdir(parents=True, exist_ok=True)
            result["_aborted"] = "retrieval_degrade_blocked"
            out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(
                f"\n[x] {label} 模式降级题占比 {degrade['degraded_ratio'] * 100:.1f}% > "
                f"{DEGRADED_RATIO_LIMIT * 100:.0f}%，对照结果不可用。\n"
                f"    两种模式的差异会被降级污染，已终止（结果留证于 {out}）。\n"
                f"    排查网络/端点后重跑，或加 --allow-degraded 强行继续。"
            )
            return 4
        print(
            f"  completion={_fmt(s.get('completion_rate'))} "
            f"ok={_fmt(s.get('overall_ok_rate'))} "
            f"recall={_fmt(s.get('citation_recall'))} "
            f"tokens={s.get('avg_tokens')} elapsed={_fmt(s.get('avg_elapsed'), 2)}s "
            f"wall={s.get('wall_clock_s')}s",
            flush=True,
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[i] 明细：{out}")
    if args.report == "md":
        # 报告路径由 out 推导（与 run_eval.py 一致），避免多一处需要手工同步的参数
        md = out.with_suffix(".md")
        md.write_text(to_markdown(result, len(items), date), encoding="utf-8")
        print(f"[i] 报告：{md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
