# -*- coding: utf-8 -*-
"""把结论一致性 judge 结果合并进评估汇总，产出「四层质量」报告。

为什么要单独做合并工具，而不是改 `app/judge.py::summarize`
-----------------------------------------------------------
`summarize()` 的口径被历史跑批、论文数字、回归测试三方引用（`tests/test_judge.py`
等）。在它里面加一个需要 LLM 调用的字段，会让「重算历史 json」这一步隐式发网络
请求，并可能改动既有分母。因此本工具**只做只读合并**：读两个已落盘的产物，
算出一份并列报告，不碰任何既有汇总口径。

四层质量（对应方案文档 §1 的能力分层）
------------------------------------
| 层 | 指标 | 含义 |
|---|---|---|
| L1 流程 | completion_rate | 走出验收闸门 |
| L2 引用 | gold_hit_rate / gold_cover_rate | 找对法条 / 依据引全 |
| L3 要点 | key_point_rate | 讲全要点（**口径偏严，非主指标**） |
| L4 结论 | conclusion_consistency_rate | **结论与金标准一致（本轮新增，真实准确率）** |

L4 的分母只含「实质作答且判定成功」的题——give_up/degraded 按设计排除。

用法
----
    PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \
      D:/ProgramData/anaconda3/envs/civil-qa/python.exe scripts/merge_conclusion_report.py \
        --eval reports/eval-v5-default-full-2026-11-24.json \
        --judge reports/conclusion-judge-full-v3-2026-11-24.json \
        --out reports/quality-four-tiers-2026-11-24.md
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import eval_conclusion as ec  # noqa: E402
from app import gold_tiers as gt  # noqa: E402


def _fmt(v, nd: int = 4) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", default="reports/eval-v5-default-full-2026-11-24.json")
    ap.add_argument("--judge", default="reports/conclusion-judge-full-v3-2026-11-24.json")
    ap.add_argument("--tiers", default="",
                    help="金标准分级 sidecar（可选）；传入后并列输出 gold_cover_required 新口径")
    ap.add_argument("--testset", default="data/eval/case_testset_v1.1.jsonl",
                    help="题集路径（与 --tiers 联合校验用）")
    ap.add_argument("--corpus-size", type=int, default=None,
                    help="语料规模（口径声明附带；缺省从 data/index/articles.jsonl 统计）")
    ap.add_argument("--kappa", default="",
                    help="KappaReport json（可选，compute_kappa --out-json 产物）；"
                         "传入后按 kappa_degradation_path 的模式声明主口径")
    ap.add_argument("--trace", default="",
                    help="trace jsonl（可选，如 logs/eval/traces.eval.jsonl）；"
                         "传入后聚合每题 ref_budget_events 时序（M6 任务 6.5）")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    ev_path, jd_path = ROOT / args.eval, ROOT / args.judge
    for p in (ev_path, jd_path):
        if not p.exists():
            print(f"[x] 文件不存在：{p}")
            return 2

    ev = json.loads(ev_path.read_text(encoding="utf-8"))
    jd = json.loads(jd_path.read_text(encoding="utf-8"))
    es, js = ev.get("summary") or {}, jd.get("summary") or {}
    meta = jd.get("meta") or {}
    rows = ev.get("rows") or []
    jrows = {r["id"]: r for r in (jd.get("rows") or [])}

    # ---- 金标准分级新口径（M2）：可选并列，历史 gold_cover 数字不回改 ----
    required_stats = None
    tier_caliber = ""
    if args.tiers:
        tiers_path, testset_path = ROOT / args.tiers, ROOT / args.testset
        if not tiers_path.exists():
            print(f"[x] tiers 文件不存在：{tiers_path}")
            return 2
        if not testset_path.exists():
            print(f"[x] 题集不存在：{testset_path}")
            return 2
        testset_items = [
            json.loads(l) for l in testset_path.read_text(encoding="utf-8").splitlines()
            if l.strip()
        ]
        corpus_size = args.corpus_size
        if corpus_size is None:
            idx = ROOT / gt.CORPUS_INDEX_PATH
            if idx.exists():
                corpus_size = sum(
                    1 for l in idx.read_text(encoding="utf-8").splitlines() if l.strip()
                )
        version = "v1.1" if "v1.1" in Path(args.testset).name else "v1"
        try:
            tiers = gt.load_gold_tiers(tiers_path, testset_items)
        except gt.GoldTierValidationError as exc:
            print(f"[x] 分级校验失败，新口径不产出（既有口径不受影响）：{exc}")
            tiers = None
        if tiers is not None:
            # rows 需要 gold 字段：从题集按 id 回填（eval rows 含 citations/status）
            gold_by_id = {str(t.get("id")): t.get("gold_articles") or [] for t in testset_items}
            enriched = [dict(r, gold=gold_by_id.get(str(r.get("id")), r.get("gold") or []))
                        for r in rows]
            required_stats = gt.gold_cover_required_rate(
                enriched, tiers, testset_version=version, corpus_size=corpus_size
            )
            tier_caliber = required_stats.caliber

    # ---- KappaReport（可选）：按预注册退化路径声明主口径（禁止事后换口径）----
    kappa_report = None
    degraded_mode = ""
    if args.kappa:
        kappa_path = ROOT / args.kappa
        if not kappa_path.exists():
            print(f"[x] KappaReport 不存在：{kappa_path}")
            return 2
        kappa_report = json.loads(kappa_path.read_text(encoding="utf-8"))
        degraded_mode = str(kappa_report.get("degraded_mode") or "")
        # 双保险：落盘时的模式与按当前字段重算的模式不一致 → 拒绝产出（防篡改）
        recalced = ec.kappa_degradation_path(
            kappa_report.get("kappa_weighted"),
            (kappa_report.get("ci95") or [None, None])[0],
        )
        if recalced != degraded_mode:
            print(f"[x] degraded_mode 不一致（落盘 {degraded_mode} vs 重算 {recalced}），拒绝产出")
            return 2

    # ---- content_ok_rate（第四层联合指标）：passed ∧ consistent ----
    merged_for_content = [
        dict(r, conclusion_verdict=(jrows.get(str(r.get("id"))) or {}).get("verdict"))
        for r in rows
    ]
    content_ok = ec.compute_content_ok_rate(merged_for_content)

    # ---- ref_budget_events（M6 任务 6.5，可选 --trace）：逐题预算时序聚合 ----
    # 只读：跑批结束后一次性扫描 trace，不改 rows；历史 trace 空事件 → 空序列。
    ref_budget_events: dict[str, list[dict]] = {}
    if args.trace:
        trace_path = ROOT / args.trace
        if not trace_path.exists():
            print(f"[!] trace 不存在，跳过 ref_budget 聚合：{trace_path}")
        else:
            from collections import defaultdict

            from app.loop.ref_budget import collect_ref_budget_events

            sessions: dict[str, list[dict]] = defaultdict(list)
            for line in trace_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                sid = str(rec.get("session") or "")
                if sid:
                    sessions[sid].append(rec)
            # session 形如 "T35-20261125-abc"：按题号前缀归组，同题多 session 合并
            by_case: dict[str, list[dict]] = defaultdict(list)
            for sid, recs in sessions.items():
                case_id = sid.split("-")[0] if "-" in sid else sid
                by_case[case_id].extend(recs)
            for case_id, recs in by_case.items():
                evs = [e.to_dict() for e in collect_ref_budget_events(recs)]
                if evs:
                    ref_budget_events[case_id] = evs

    # ---- 关键交叉表：既有指标 vs 结论判定 ----
    # 这是本报告最有价值的部分：直接暴露「指标高但结论错」的形态。
    contra = [r for r in rows if (jrows.get(r.get("id")) or {}).get("verdict") == ec.VERDICT_CONTRADICT]
    contra_high_prec = [r for r in contra if (r.get("precision") or 0) >= 0.5]
    contra_high_kp = [r for r in contra if (r.get("key_point_rate") or 0) >= 0.5]
    passed_but_contra = [r for r in contra if r.get("status") == "passed"]

    lines: list[str] = []
    lines.append("# 四层质量报告（含结论正确性）")
    lines.append("")
    lines.append(f"> 评估产物：`{args.eval}`")
    lines.append(f"> judge 产物：`{args.judge}`（judge 模型 `{meta.get('judge_model')}`）")
    lines.append("> 判定口径：三档 `consistent/partial/contradict`，rubric 见 `app/eval_conclusion.py`")
    lines.append("")
    lines.append("## 0. 四层指标并列")
    lines.append("")
    lines.append("| 层 | 指标 | 值 | 说明 |")
    lines.append("|---|---|---|---|")
    lines.append(f"| L1 流程 | completion_rate | {_fmt(es.get('completion_rate'))} | 走出验收闸门（实质作答率，非法律正确率） |")
    lines.append(f"| L2 引用 | gold_hit_rate | {_fmt(es.get('gold_hit_rate'))} | 至少引到 1 条 gold |")
    lines.append(f"| L2 引用 | gold_cover_rate | {_fmt(es.get('gold_cover_rate'))} | gold 全部引全（严格下界，历史口径不回改） |")
    if required_stats is not None:
        lines.append(
            f"| L2 引用 | **gold_cover_required_rate** | **{_fmt(required_stats.rate)}** | "
            f"**必需条文引全（分级口径 `{tier_caliber}`，分母 {required_stats.n_denominator}；"
            f"无分级题按全 gold 保守处理 {len(required_stats.tier_missing_ids)} 题）** |"
        )
    lines.append(f"| L2 引用 | citation_precision | {_fmt(es.get('citation_precision'))} | 引用精确率（集合口径） |")
    lines.append(
        f"| **L4 结论** | **conclusion_consistency_rate** | **{_fmt(js.get('conclusion_consistency_rate'))}** | "
        f"**结论与金标准一致（严格口径，分母 {js.get('conclusion_n_judged')} 题）** |"
    )
    lines.append(
        f"| L4 结论 | conclusion_not_wrong_rate | {_fmt(js.get('conclusion_not_wrong_rate'))} | 未出现结论矛盾（宽松口径） |"
    )
    if content_ok.rate is not None:
        lines.append(
            f"| L4 结论 | content_ok_rate | {_fmt(content_ok.rate)} | "
            f"passed ∧ consistent（联合判定，分母 {content_ok.n_denominator} 全部题；"
            f"≤ completion 恒成立） |"
        )
    lines.append("")
    if degraded_mode:
        # κ 退化路径：主口径模式由 KappaReport 预注册产出（禁止事后换口径）
        _mode_desc = {
            "three_tier": "三档主口径（conclusion_consistency_rate）",
            "binary": "二元退化口径（conclusion_not_wrong_rate，κ ∈ [0.4, 0.6)）",
            "manual": "judge 降级为缺陷发现工具（κ < 0.4 或 CI 跨阈），主表转人工全量判定",
        }
        lines.append(
            f"> **主口径声明（κ 退化路径）**：`{degraded_mode}` —— "
            f"{_mode_desc.get(degraded_mode, degraded_mode)}。"
            f"KappaReport：加权 κ = {_fmt((kappa_report or {}).get('kappa_weighted'))}、"
            f"CI95 = {(kappa_report or {}).get('ci95')}、"
            f"标注者数 = {(kappa_report or {}).get('annotator_count')}。"
        )
        lines.append("")
    # correctness_rate 语义澄清（口径只加脚注不改数字，spec 5.1.1 规则 10）
    lines.append(
        "> semantic_note：既有 `correctness_rate` 是**实质作答率，非法律正确率**"
        "（由 answer_status 派生：status == passed 且实质作答）。"
        "法律正确性以 L4 conclusion_consistency_rate 为准，两者不可混用。"
    )
    # 口径隔离检查：本报告 metric_table 若含双口径并列，聚合字段必须分列呈现
    _metric_rows = [
        {"metric": "gold_cover_rate", "caliber": str(ev.get("meta", {}).get("caliber", {}).get(
            "testset_version", "")) or "", "value": es.get("gold_cover_rate")},
    ]
    if required_stats is not None:
        _metric_rows.append({
            "metric": "gold_cover_required_rate",
            "caliber": tier_caliber.split("/")[0] if tier_caliber else "",
            "value": required_stats.rate,
        })
    # v1/v1.1 双口径并列分列合法；同名顶层聚合（会引发混算）由
    # gt.assert_single_caliber 机械拦截——这里主动校验一次，
    # 双口径来源不同名的场景不触发。
    try:
        gt.assert_single_caliber({"metric_table": _metric_rows,
                                  "gold_cover_rate": es.get("gold_cover_rate")})
    except gt.CaliberViolationError as exc:
        print(f"[x] {exc}")
        return 2
    lines.append(
        "> 口径声明：v1 / v1.1 双口径数字只并列分列，禁止均值/求和/差值等跨口径聚合"
        "（`assert_single_caliber` 机械拦截）。"
    )
    lines.append("")

    # ---- M6（任务 6.5）：失败归因 + 引用预算序列并列呈现 ----
    # 数据源：eval summary 的 fail_attribution（结构化失败 reason_code 分布）
    # + 可选 trace（--trace）聚合出的 ref_budget_events 时序。
    fa = es.get("fail_attribution") or {}
    structured = fa.get("structured_reason_counts") or {}
    if structured or fa.get("uninformative_give_up_ids") is not None:
        lines.append("## 0b. 失败归因（结构化终局 reason_code 分布）")
        lines.append("")
        lines.append("| 归因形态 | 题数 | 题号 |")
        lines.append("|---|---|---|")
        _labels = {
            "ref_overlimit_unconverged": "引用超限未收敛（结构化终局）",
            "zero_citation_unconverged": "零引用未收敛（结构化终局）",
            "protocol_or_scope": "协议失败 / 范围拦截",
            "unclassified_give_up": "**无信息量 give_up（须修复）**",
        }
        for k, v in structured.items():
            lines.append(
                f"| {_labels.get(k, k)} | {v.get('n', 0)} | {', '.join(map(str, v.get('ids', [])))} |"
            )
        uninf = fa.get("uninformative_give_up_ids")
        if uninf is not None and not structured.get("unclassified_give_up"):
            lines.append("| 无信息量 give_up | 0 | —（定向病题零无信息量的直接证据） |")
        lines.append("")
    if ref_budget_events:
        lines.append("### 引用预算序列（ref_budget_events，逐题）")
        lines.append("")
        lines.append("| 题 | 时序（轮次/形态） |")
        lines.append("|---|---|")
        for case_id, evs in ref_budget_events.items():
            seq = " → ".join(
                f"{e['turn']}:{e['kind']}" + (f"({e['payload'].get('form')})"
                                              if e["payload"].get("form") else "")
                for e in evs
            )
            lines.append(f"| {case_id} | {seq} |")
        lines.append("")
        lines.append(
            "> 序列语义：conflict（第 N 轮冲突）→ guidance（削减指引下发）→ "
            "retry（重试判定）→ final（收敛 / 终局形态）。历史 trace 无事件时该题为空序列。"
        )
        lines.append("")

    lines.append("## 1. 判定分布")
    lines.append("")
    counts = js.get("conclusion_verdict_counts") or {}
    lines.append("| 判定 | 题数 | 含义 |")
    lines.append("|---|---|---|")
    lines.append(f"| consistent | {counts.get('consistent', 0)} | 结论方向/数值/主体均相容 |")
    lines.append(f"| partial | {counts.get('partial', 0)} | 方向对但缺关键限定 |")
    lines.append(f"| contradict | {counts.get('contradict', 0)} | 结论错误（C1–C4） |")
    lines.append(f"| 未判定 | {js.get('conclusion_n_unjudged', 0)} | 按设计排除或执行故障（见下） |")
    lines.append("")
    fail = meta.get("fail_kind_counts") or {}
    if fail:
        lines.append("未判定分类：")
        lines.append("")
        lines.append("| 原因 | 题数 | 说明 |")
        lines.append("|---|---|---|")
        _why = {
            "skipped_non_substantive": "give_up/degraded：没有实质答案，不是「结论错」而是「没结论」",
            "skipped_multi_turn": (
                "多轮题：`row.question` 是首轮问题、`row.answer` 是末轮答案、"
                "`gold.conclusion` 是两轮合并标注，三者不同源。用它判会系统性制造假 contradict"
                "（实测 T59/T60 均因此误判）"
            ),
            "skipped_no_gold": "题集缺 conclusion 字段",
            "judge_none": "judge 有调用但输出无法解析（须复核 prompt）",
        }
        for k, v in fail.items():
            lines.append(f"| `{k}` | {v} | {_why.get(k, '执行故障：须重跑，不可计入任何比率')} |")
        lines.append("")
        unexp = meta.get("unexplained_missing_ids") or []
        if unexp:
            lines.append(f"> ⚠️ **执行故障题（必须重跑，不可计入任何比率）**：{', '.join(unexp)}")
            lines.append("")

    lines.append("## 2. 关键证据：「指标高但结论错」")
    lines.append("")
    lines.append(
        f"contradict 共 **{len(contra)}** 题，其中："
        f"**{len(contra_high_prec)} 题 citation_precision ≥ 0.5**、"
        f"**{len(contra_high_kp)} 题 key_point_rate ≥ 0.5**、"
        f"**{len(passed_but_contra)} 题 status=passed**。"
    )
    lines.append("")
    if contra:
        lines.append("| 题 | status | precision | key_point | 引用条数 | 命中条款 | 判据 |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in contra:
            j = jrows.get(r.get("id")) or {}
            lines.append(
                f"| {r.get('id')} | {r.get('status')} | {_fmt(r.get('precision'), 2)} | "
                f"{_fmt(r.get('key_point_rate'), 2)} | {len(r.get('citations') or [])} | "
                f"{j.get('rule') or '-'} | {(j.get('reason') or '')[:40]} |"
            )
        lines.append("")

    lines.append("## 3. 口径与局限（必须随数字一起引用）")
    lines.append("")
    lines.append(
        f"1. **L4 的 judge 与生成模型{'同源' if 'nemotron' in str(meta.get('judge_model')) else '异源'}**"
        f"（judge=`{meta.get('judge_model')}`）。同源存在 self-enhancement 风险，"
        "论文须写明，并以人工 κ 校准为可信度支撑。"
    )
    lines.append(
        "2. **L4 已做单标注者 κ 校准，但偏差单向偏松**：随机分层 30 题（seed=20261124）"
        "加权 κ=0.8609（CI 0.661–0.973），4/4 条分歧全部是「该判更重却判轻」。"
        "**因此本表的 L4 数字是乐观上界**（同样本人工口径严格一致率仅 0.5862）。"
        "详见 `reports/kappa-裁定-2026-11-24.md`。"
    )
    lines.append(
        "2b. **进论文主表还缺两条前置**：① 双人盲标算标注者间 κ（当前只有单标注者）；"
        "② 异源 judge 交叉验证（Gemini 端点在本机代理下不可达，本轮未做）。"
    )
    lines.append(
        "3. **L4 分母 ≠ 100**：give_up/degraded 无实质答案，按设计排除。"
        "这与既有 `correctness_rate` 的做法一致（其分母也只含实质作答题）。"
    )
    lines.append(
        "4. **L3 `key_point_rate` 不应作主指标**：实测 252 条「缺失要点」中 85.3% 是概括措辞"
        "无法与条文正文对齐（非真遗漏）。"
    )
    lines.append(
        "5. **既有 `correctness_rate` 不是法律正确率**：它由 `answer_status` 派生"
        "（`app/judge.py:449-454`），只表示「实质作答且过验收」。**不要把 L4 与它混为一谈。**"
    )
    lines.append("")

    text = "\n".join(lines)
    if args.out:
        out = ROOT / args.out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"[i] 报告已写入 {out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
