# -*- coding: utf-8 -*-
"""最终质量裁决报告生成器（M6，任务 6.4）：预注册判据 → 逐项只读核对。

为什么必须有这个脚本
--------------------
项目现有 12 篇预注册文档全是 Markdown，判据只能靠人读、无法自动核对。
「跑前落盘判据」目前是**纪律**，不是**机制**。本脚本把它变成机制：
1. 启动时核验 criteria JSON 的 mtime **早于**评测产物 mtime（预注册时间戳核验，
   不满足即拒绝产出——判负重跑，禁止事后择优）；
2. 逐项比对判据（实测值 / 口径 / 达标判定 / 未达项归因）；
3. 判据引用的指标在产物中缺失 → 显式判 `metric_missing`（不静默跳过）；
4. 口径混算 → 复用 `app.gold_tiers.assert_single_caliber` 机械拦截并退回；
5. 产出 markdown + json 双格式裁决报告，结论性数字附 evidence_level。

纪律
----
- **只读消费**：不修改任何输入产物（eval / judge / tiers / criteria）；
- 判据逐项表是唯一结论来源，`verdict` 字段只在有 metric_missing 或未达项时降级；
- 退出码：0 = 判据逐项产出（无论是否全部达标），2 = 前置校验失败。

用法
----
    python scripts/run_final_verdict.py \
      --criteria docs/preregister/final-verdict-qa_quality_repair.json \
      --eval reports/eval-final.json --judge reports/conclusion-judge-final.json \
      --tiers data/eval/case_testset_v1.1.gold_tier.jsonl \
      --testset data/eval/case_testset_v1.1.jsonl \
      --out reports/final-verdict-2026-11-25
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import gold_tiers as gt  # noqa: E402

EvidenceLevel = Literal["实测", "代码事实", "人工判定", "外部文献", "待验证假设"]

#: 判据 metric 名 → 数据来源（eval 产物 / judge 产物）。
_EVAL_METRICS = {
    "gold_cover_rate", "completion_rate", "citation_precision",
    "citation_precision_v11", "gold_hit_rate", "key_point_rate",
    "gold_cover_rate_in_passed", "over_cite_rate", "over_cite_rate_last_turn",
}
_JUDGE_METRICS = {
    "conclusion_consistency_rate", "conclusion_not_wrong_rate",
    "conclusion_mean_score", "cross_agreement_rate",
}


class PreregisterViolationError(Exception):
    """预注册前置条件不满足（时间戳倒置 / schema 非法）。"""


@dataclass(frozen=True)
class VerdictRow:
    metric: str
    threshold: float
    caliber: str
    scope: str
    op: str
    measured: float | None
    passed: bool | None
    attribution: str
    evidence_level: str = "实测"
    note: str = ""
    caliber_match: bool = True

    @property
    def status(self) -> str:
        if not self.caliber_match:
            return "caliber_mismatch"
        if self.measured is None:
            return "metric_missing"
        if self.passed is None:
            return "metric_missing"
        return "passed" if self.passed else "failed"

    def to_dict(self) -> dict:
        return {
            "metric": self.metric,
            "threshold": self.threshold,
            "caliber": self.caliber,
            "scope": self.scope,
            "op": self.op,
            "measured": self.measured,
            "passed": self.passed,
            "status": self.status,
            "attribution": self.attribution,
            "evidence_level": self.evidence_level,
            "note": self.note,
            "caliber_match": self.caliber_match,
        }


@dataclass
class FinalVerdictReport:
    experiment_id: str
    rows: list[VerdictRow] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    @property
    def n_passed(self) -> int:
        return sum(1 for r in self.rows if r.status == "passed")

    @property
    def n_failed(self) -> int:
        return sum(1 for r in self.rows if r.status == "failed")

    @property
    def n_missing(self) -> int:
        return sum(1 for r in self.rows if r.status == "metric_missing")

    @property
    def n_mismatch(self) -> int:
        return sum(1 for r in self.rows if r.status == "caliber_mismatch")

    @property
    def n_unadjudicable(self) -> int:
        return sum(1 for r in self.rows if r.status == "unadjudicable")

    #: judge 产物可用作裁决必须齐全的三元元数据（P-7，2026-12-13）。
    #:
    #: 为什么是这三项：`generator_model` 决定 judge 是否与生成模型同源
    #: （self-enhancement），`swap` 决定是否做过双位互换，`kappa` 决定 judge
    #: 是否经过人工校准。缺任一项，该 judge 产物按项目纪律**不可用于裁决**——
    #: 历史 22 份产物这三项全缺（`generator_model` 0/22、`swap=True` 0/22、
    #: 含 `kappa` 0/22），却一直被当作实测值引用。本属性是那条纪律的代码化。
    JUDGE_META_REQUIRED = ("generator_model", "swap", "kappa")

    def judge_meta_gaps(self) -> list[str]:
        """返回 judge 产物缺失的必需元数据项（空列表 = 齐全或未提供 judge 产物）。"""
        jm = self.meta.get("judge_meta")
        if jm is None:
            return []
        missing: list[str] = []
        for key in self.JUDGE_META_REQUIRED:
            val = jm.get(key)
            if val is None or (key == "swap" and val is False and not jm.get("swap_attempted")):
                # `swap=False` 本身是合法值（「没做互换」），但它同样意味着
                # 「未做双位互换」⇒ 该维度不可裁决。故 swap 必须为 True 才算齐全。
                missing.append(key)
        return missing

    def verdict(self) -> str:
        # 优先级：未达（failed）最高——不能因存在缺失项而掩盖「有判据未达标」，
        # 否则极易被误读为「只是一项数据没采集」（违反不带病宣称达成纪律）。
        if self.n_failed:
            return "not_met"
        # P-7：判据全过，但 judge 元数据不全 ⇒ 结论正确性这一类判据**不可裁决**。
        # 放在 failed 之后、incomplete 之前：它比「指标缺失」更接近「有结论但不能下」。
        if self.n_unadjudicable or self.judge_meta_gaps():
            return "unadjudicable"
        if self.n_mismatch:
            return "incomplete(caliber_mismatch)"
        if self.n_missing:
            return "incomplete(metric_missing)"
        return "all_passed"

    def to_dict(self) -> dict:
        return {
            "experiment_id": self.experiment_id,
            "meta": self.meta,
            "summary": {
                "n_criteria": len(self.rows),
                "n_passed": self.n_passed,
                "n_failed": self.n_failed,
                "n_metric_missing": self.n_missing,
                "n_caliber_mismatch": self.n_mismatch,
                "n_unadjudicable": self.n_unadjudicable,
                "judge_meta_missing": self.judge_meta_gaps(),
                "verdict": self.verdict(),
            },
            "rows": [r.to_dict() for r in self.rows],
        }

    def to_markdown(self) -> str:
        lines = [
            f"# 最终质量裁决 · {self.experiment_id}",
            "",
            f"> 预注册判据：`{self.meta.get('criteria_file')}`（mtime {self.meta.get('criteria_mtime')}）",
            f"> 评测产物：`{self.meta.get('eval_file')}`（mtime {self.meta.get('eval_mtime')}）",
            f"> judge 产物：`{self.meta.get('judge_file')}`",
            "> 时间戳核验：判据 mtime 早于评测产物 mtime（预注册成立）",
            "",
            "## 判据逐项",
            "",
            "| # | 指标 | 口径 | 门槛 | 实测 | 判定 | 依据分级 | 说明 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for i, r in enumerate(self.rows, 1):
            th = f"{r.op} {r.threshold}"
            measured = "—" if r.measured is None else f"{r.measured:.4f}"
            lines.append(
                f"| {i} | {r.metric} | {r.caliber} | {th} | {measured} | "
                f"**{r.status}** | {r.evidence_level} | {r.attribution} |"
            )
        lines += [
            "",
            "## 结论",
            "",
            f"- 判据总数 **{len(self.rows)}**；达标 **{self.n_passed}**；"
            f"未达 **{self.n_failed}**；指标缺失 **{self.n_missing}**。",
            f"- 判定：**{self.verdict()}**",
            "",
            "> 说明：未达项附归因，不带病宣称达成；指标缺失不静默跳过。"
            "v1 / v1.1 双口径并列分列，禁止均值/求和/差值等跨口径聚合。",
        ]
        return "\n".join(lines) + "\n"


#: 判据 metric 名别名（预注册文档口径 → 产物实际字段名）。
#: 预注册文件已冻结不可改；产物字段名以既有评测契约为准（单一事实源），
#: 由别名表在裁决侧适配，避免「字段名不同 → 误判 metric_missing」。
_METRIC_ALIASES = {
    "citation_precision_v11": "citation_precision",
    "conclusion_consistency": "conclusion_consistency_rate",
}


def _lookup_metric(metric: str, ev_summary: dict, jd_summary: dict, cross: dict, computed: dict) -> float | None:
    """按 metric 名取实测值（产物缺失返回 None → metric_missing）。

    支持预注册文档字段与产物字段的别名适配（见 `_METRIC_ALIASES`）。
    """
    metric = _METRIC_ALIASES.get(metric, metric)
    if metric in computed:
        return computed[metric]
    if metric in _EVAL_METRICS and metric in ev_summary:
        v = ev_summary.get(metric)
        return float(v) if isinstance(v, (int, float)) else None
    if metric in _JUDGE_METRICS:
        if metric == "cross_agreement_rate" and isinstance(cross, dict):
            v = cross.get("cross_agreement_rate")
        else:
            v = jd_summary.get(metric)
        return float(v) if isinstance(v, (int, float)) else None
    # 兜底：先 eval 后 judge（仅限已知数值字段，避免取到 None/字符串）
    for src in (ev_summary, jd_summary):
        v = src.get(metric)
        if isinstance(v, (int, float)):
            return float(v)
    return None


def _compute_disease_zero_uninformative(ev_rows: list[dict]) -> float | None:
    """定向病题「无信息量 give_up」数（结构化失败 reason_code 缺失即无信息量）。"""
    if not ev_rows:
        return None
    give_ups = [r for r in ev_rows if str(r.get("status")) == "give_up"]
    uninformative = 0
    for r in give_ups:
        checks = [str(c) for c in (r.get("checks") or [])]
        structured = any(
            c in ("REF_OVERLIMIT_UNCONVERGED", "ZERO_CITATION_UNCONVERGED",
                  "zero_cite_early_exit")
            for c in checks
        )
        if not structured:
            uninformative += 1
    return float(uninformative)


def build_final_verdict(
    criteria_path: str | Path,
    eval_path: str | Path,
    judge_path: str | Path,
    tiers_path: str | Path | None = None,
    testset_path: str | Path | None = None,
    baseline_eval_path: str | Path | None = None,
) -> FinalVerdictReport | int:
    """构建裁决报告（不落盘）。返回报告或退出码 2（前置校验失败）。

    `baseline_eval_path`：对照产物（用于 tokens_per_item_ratio 等相对判据）；
    缺省时相对判据按 metric_missing 处理。
    """
    criteria_p = Path(criteria_path)
    eval_p = Path(eval_path)
    judge_p = Path(judge_path)
    for p, name in ((criteria_p, "criteria"), (eval_p, "eval"), (judge_p, "judge")):
        if not p.exists():
            print(f"[x] {name} 文件不存在：{p}")
            return 2

    # 预注册时间戳核验：判据必须早于评测产物（禁止事后择优）
    c_mtime = criteria_p.stat().st_mtime
    e_mtime = eval_p.stat().st_mtime
    if c_mtime >= e_mtime:
        print(
            "[x] 预注册时间戳核验失败：criteria 文件不比评测产物更早\n"
            f"    criteria mtime = {c_mtime:.0f} ≥ eval mtime = {e_mtime:.0f}\n"
            "    判据必须跑前冻结；请重跑判据落盘后再产出裁决（判负重跑路径）。"
        )
        return 2

    try:
        criteria = json.loads(criteria_p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"[x] criteria JSON 非法：{exc}")
        return 2
    if not criteria.get("experiment_id") or not isinstance(criteria.get("criteria"), list):
        print("[x] criteria 缺 experiment_id / criteria 字段（schema 非法）")
        return 2

    ev = json.loads(eval_p.read_text(encoding="utf-8"))
    jd = json.loads(judge_p.read_text(encoding="utf-8"))
    ev_summary, jd_summary = ev.get("summary") or {}, jd.get("summary") or {}
    cross = jd.get("cross_validation") or {}
    ev_rows = ev.get("rows") or []

    # 口径隔离：双口径并列只允许分列（任何混算来源退回）
    try:
        gt.assert_single_caliber({"metric_table": ev_summary.get("metric_table") or []})
    except gt.CaliberViolationError as exc:
        print(f"[x] 口径混算被拦截，裁决退回：{exc}")
        return 2

    # 计算字段（产物里没有、但可由 rows + tiers 导出的口径）
    computed: dict[str, float] = {}
    if "disease_zero_uninformative_give_up" in {
        c.get("metric") for c in criteria["criteria"]
    }:
        v = _compute_disease_zero_uninformative(ev_rows)
        if v is not None:
            computed["disease_zero_uninformative_give_up"] = v
    if tiers_path and testset_path and Path(tiers_path).exists() and Path(testset_path).exists():
        try:
            testset_items = [
                json.loads(l) for l in Path(testset_path).read_text(encoding="utf-8").splitlines()
                if l.strip()
            ]
            tiers = gt.load_gold_tiers(tiers_path, testset_items)
            gold_by_id = {str(t.get("id")): t.get("gold_articles") or [] for t in testset_items}
            enriched = [
                dict(r, gold=gold_by_id.get(str(r.get("id")), r.get("gold") or []))
                for r in ev_rows
            ]
            version = "v1.1" if "v1.1" in Path(testset_path).name else "v1"
            stats = gt.gold_cover_required_rate(enriched, tiers, testset_version=version)
            computed["gold_cover_required_rate"] = stats.rate
        except gt.GoldTierValidationError as exc:
            print(f"[!] tiers 校验失败（该判据按 metric_missing 处理）：{exc}")

    # tokens_per_item_ratio（相对判据）：题均 token 与对照基线的比值。
    # 基线由 `baseline_eval_path` 提供；缺省 → metric_missing（不猜基线）。
    if "tokens_per_item_ratio" in {c.get("metric") for c in criteria["criteria"]}:
        if baseline_eval_path and Path(baseline_eval_path).exists():
            base_rows = (json.loads(
                Path(baseline_eval_path).read_text(encoding="utf-8")
            ).get("rows") or [])
            base_tok = [
                r.get("tokens") for r in base_rows
                if isinstance(r.get("tokens"), (int, float))
            ]
            cur_tok = [
                r.get("tokens") for r in ev_rows
                if isinstance(r.get("tokens"), (int, float))
            ]
            if base_tok and cur_tok:
                computed["tokens_per_item_ratio"] = round(
                    (sum(cur_tok) / len(cur_tok)) / (sum(base_tok) / len(base_tok)), 4
                )

    report = FinalVerdictReport(
        experiment_id=str(criteria["experiment_id"]),
        meta={
            "criteria_file": str(criteria_path),
            "eval_file": str(eval_path),
            "judge_file": str(judge_path),
            "criteria_mtime": int(c_mtime),
            "eval_mtime": int(e_mtime),
            "product_caliber": str((ev_summary.get("caliber") or {}).get("testset_version") or ""),
            "baseline_eval_file": str(baseline_eval_path) if baseline_eval_path else "",
        },
    )
    for c in criteria["criteria"]:
        metric = str(c.get("metric") or "")
        threshold = float(c.get("threshold") or 0.0)
        op = str(c.get("op") or ">=")
        row_caliber = str(c.get("caliber") or "")
        # 口径校验（M6）：判据口径与产物口径不一致 → caliber_mismatch，
        # 不用错口径数字判负（v1 判据 0.24 不能拿 v1.1 的 0.15 去比）。
        row_scope = str(c.get("scope") or "")
        # 口径/适用范围校验（M6）：
        # ① 题集版本判据（caliber=v1/v1.1）→ 与产物 caliber 比对；
        # ② disease_set 判据 → 用 scope 比对（产物 sampling.how 非 disease_set 即不适用），
        #    因为它的 caliber 字段是用途标签而非题集版本。
        # 不适用的行不参与判定（不用错口径数字判负）。
        product_caliber = str((ev_summary.get("caliber") or {}).get("testset_version") or "")
        product_scope = str(((ev_summary.get("sampling") or {}).get("how")) or "full")
        caliber_match = True
        if row_scope == "disease_set" and product_scope != "disease_set":
            caliber_match = False
        elif row_caliber in ("v1", "v1.1") and product_caliber and row_caliber != product_caliber:
            caliber_match = False
        measured = _lookup_metric(metric, ev_summary, jd_summary, cross, computed)
        passed: bool | None = None
        attribution = ""
        if not caliber_match:
            attribution = (
                f"口径/适用范围不匹配（caliber_mismatch）：判据 {row_caliber}/{row_scope}，"
                f"产物 {product_caliber}/{product_scope}；该行不参与判定（须分列两张裁决）"
            )
            measured = None
        elif measured is None:
            attribution = "指标在产物中缺失（metric_missing，不静默跳过）"
        else:
            if op == ">=":
                passed = measured >= threshold
            elif op == "<=":
                passed = measured <= threshold
            elif op == "delta>=":
                base = c.get("baseline")
                base = float(base) if isinstance(base, (int, float)) else 0.0
                passed = (measured - base) >= threshold
            else:
                attribution = f"未知比较方向 op={op}"
            if passed is False:
                attribution = (
                    f"实测 {measured:.4f} 未达 {op} {threshold}"
                    f"；归因见 fail_attribution / 预注册依据：{c.get('rationale', '')[:80]}"
                )
        report.rows.append(VerdictRow(
            metric=metric,
            threshold=threshold,
            caliber=row_caliber,
            scope=str(c.get("scope") or ""),
            op=op,
            measured=measured,
            passed=passed,
            attribution=attribution,
            evidence_level="实测",
            note=str(c.get("rationale") or "")[:160],
            caliber_match=caliber_match,
        ))
    return report


def run_final_verdict(
    criteria_path: str | Path,
    eval_path: str | Path,
    judge_path: str | Path,
    tiers_path: str | Path | None = None,
    testset_path: str | Path | None = None,
    *,
    baseline_eval_path: str | Path | None = None,
    out_prefix: str | Path | None = None,
) -> int:
    """最终质量裁决入口（设计契约签名）：返回进程退出码。

    0 = 判据逐项产出（无论是否全部达标）；2 = 前置校验失败。
    给出 `out_prefix` 时落盘 markdown + json 双格式（只读消费，不改任何输入产物）。
    """
    result = build_final_verdict(
        criteria_path, eval_path, judge_path,
        tiers_path=tiers_path, testset_path=testset_path,
        baseline_eval_path=baseline_eval_path,
    )
    if isinstance(result, int):
        return result
    if out_prefix is not None:
        out = ROOT / out_prefix
        out.parent.mkdir(parents=True, exist_ok=True)
        json_path = out.with_suffix(".json")
        md_path = out.with_suffix(".md")
        tmp = json_path.with_name(json_path.name + ".tmp")
        tmp.write_text(
            json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp.replace(json_path)
        md_path.write_text(result.to_markdown(), encoding="utf-8")
        print(f"[i] 裁决报告：{json_path} / {md_path}")
    print(result.to_markdown())
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="最终质量裁决（预注册判据只读核对）")
    ap.add_argument("--criteria", required=True, help="预注册判据 JSON（跑前冻结）")
    ap.add_argument("--eval", required=True, help="全量评测产物 JSON")
    ap.add_argument("--judge", required=True, help="结论判定产物 JSON")
    ap.add_argument("--tiers", default="", help="金标准分级 sidecar（可选，贡献新口径判据）")
    ap.add_argument("--testset", default="data/eval/case_testset_v1.1.jsonl")
    ap.add_argument("--baseline-eval", default="",
                    help="对照产物 JSON（可选；供 tokens_per_item_ratio 等相对判据）")
    ap.add_argument("--out", default="reports/final-verdict", help="输出前缀（.md 与 .json 双格式）")
    args = ap.parse_args(argv)

    return run_final_verdict(
        args.criteria, args.eval, args.judge,
        tiers_path=args.tiers or None,
        testset_path=args.testset,
        baseline_eval_path=args.baseline_eval or None,
        out_prefix=args.out,
    )


if __name__ == "__main__":
    raise SystemExit(main())
