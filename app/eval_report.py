"""All workbench views use the same immutable judgments."""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone

from .eval import add_costs
from .eval_health import summarize_health
from .eval_store import required
from .judge import JudgeResult, failure_kind, summarize


def defects(codes, stripped_count=None):
    """Keep diagnostic evidence in raw rows, separate from attributed defects."""
    return [code for code in codes if failure_kind(code, stripped_count) != "info"]


def reason(code):
    labels = {
        "runner_error": "执行器异常", "gate:transport_failure": "模型连接失败", "gate:protocol_failure": "模型协议异常",
        "gate:idle_loop": "循环无进展", "gate:stuck_on_search": "重复检索", "gate:action_budget": "操作预算耗尽",
        "anchor_blocking": "引用锚定拦截", "number_anchor_failed": "条号锚定失败", "retry_exhausted": "重试次数耗尽",
        "repeated_answer": "重复提交答案",
    }
    label = next((text for prefix, text in labels.items() if code.startswith(prefix)), "验收未通过")
    return f"{label}（{code}）"


def aggregate(records, mode, kind):
    rows = [row for row, _ in records]
    results = [JudgeResult(**values) for _, values in records]
    summary = summarize(results)
    summary.setdefault("defect_counts", {})
    summary["retrieval_health_counts"] = summarize_health(rows)
    if summary["retrieval_health_counts"]["disabled"]:
        disabled = [row.get("disabled_layers") for row in rows if row.get("retrieval_health") == "disabled"]
        if all(layers == disabled[0] for layers in disabled):
            summary["disabled_layers"] = disabled[0]
    if rows:
        add_costs(summary, rows, mode, kind)
    else:
        summary.update(
            mode=mode,
            must_not_kind=kind,
            completion_rate=None,
            overall_ok_rate=None,
            n_ok_rate_denominator=0,
            n_ok_needs_review=0,
            n_review_required=0,
            by_category={},
        )
    summary["completion_rate_denominator"] = len(rows)
    summary["denominators"] = {
        key: sum(r.get(key) is not None for r in rows)
        for key in ["precision", "recall", "key_point_rate", "elapsed", "tokens", "rounds"]
    }
    levels = {}
    for row, jr in zip(rows, results):
        levels.setdefault(row.get("level") or "未标注", []).append(jr)
    summary["by_level"] = {}
    for level, items in levels.items():
        group = summarize(items)
        summary["by_level"][level] = dict(
            n=len(items),
            pass_rate=group["completion_rate"],
            ok_rate=group["overall_ok_rate"],
            ok_rate_denominator=group["n_ok_rate_denominator"],
        )
    return summary


def detail(store, uid, rid, position):
    with store.db() as c:
        run = store.owned(c, uid, rid)
        data = required(
            c.execute(
                "SELECT row_json,turns_json FROM eval_rows WHERE run_id=? AND position=?", (rid, position)
            ).fetchone()
        )
        item = json.loads(run["items_json"])[position - 1]
        row = json.loads(data["row_json"])
        gold = row["gold"]
        basis = dict(
            defects=defects(row['failure_types'], row.get('stripped_count')),
            gold=gold,
            hits=[x for x in gold if x in row["citations"]],
            missing=[x for x in gold if x not in row["citations"]],
            key_points=item.get("key_points", []),
            key_points_missing=row["key_points_missing"],
            must_not=item.get("must_not", []),
            must_not_hit=row["must_not_hit"],
            refusal_expected=not row["answerable"],
            refusal_ok=row["refusal_ok"],
            ok=row["ok"],
        )
        return dict(
            row=row,
            turns=json.loads(data["turns_json"]),
            basis=basis,
            prefix=aggregate(store.records(c, rid, position), run["mode"], run["must_not_kind"]),
        )


def candidate(row):
    return (row.get("ok") is not True or row.get("review_required") or row.get("execution_failure")
            or bool(row.get("stripped_count")))


def md(value):
    text = html.escape(" ".join(str(value).splitlines()))
    return re.sub(r"([\\`*_{}\[\]()#+!|~])", r"\\\1", text)


def _date(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _rate(value, denominator):
    return "—（0）" if value is None else f"{value:.1%}（{denominator}）"


def render(run, summary, rows):
    n = summary["n"]
    lines = [
        f"# 质量评测报告 · {md(run['id'])}",
        "",
        f"测试集：{md(run['set_name'])} · {md(run['version'])}",
        f"开始：{_date(run['started_at'])} · 耗时 {run['elapsed_s']:.2f} 秒 · {n}/{run['total']} 题",
        f"模式：{md(run['mode'])} / {md(run['driver'])} · 模型：{md(run['model'])}",
        "",
        "## 实测指标",
        "",
        "验收通过只表示满足系统验收条件，不能证明法律结论正确。综合合格率排除待人工核的题。",
        "",
        "| 指标 | 数值（分母） |",
        "|---|---:|",
    ]
    for label, key, count in [
        ("验收通过率", "completion_rate", n),
        ("综合合格率", "overall_ok_rate", summary["n_ok_rate_denominator"]),
        ("引用准确度", "citation_precision", summary["denominators"]["precision"]),
        ("引用覆盖度", "citation_recall", summary["denominators"]["recall"]),
        ("要点覆盖率", "key_point_rate", summary["denominators"]["key_point_rate"]),
        ("执行失败率", "execution_failure_rate", n),
        ("拒答准确率", "refusal_accuracy", summary["refusal_accuracy_denominator"]),
    ]:
        lines.append(f"| {label} | {_rate(summary[key], count)} |")
    lines.extend(
        [
            "",
            f"待人工核 {summary['n_ok_needs_review']} 题，需复核 {summary['n_review_required']} 题。",
            f"每题平均 {summary['avg_rounds']} 轮，{summary['avg_tokens']} Token，{summary['avg_elapsed']} 秒。",
        ]
    )
    health = summary.get("retrieval_health_counts") or summarize_health(rows)
    lines.extend([
        "", "## 检索条件", "",
        f"已提交 {n} 题，正常 {health['healthy']} 题，主动关闭 {health['disabled']} 题，"
        f"曾降级 {health['degraded']} 题，未检索 {health['no_search']} 题，未知 {health['unknown']} 题。",
    ])
    if summary.get('disabled_layers'):
        names = {'vector': '向量检索', 'rerank': '精排'}
        lines.append('主动关闭项为' + '、'.join(names[k] for k in summary['disabled_layers'] if k in names) + '。')
    if (health['degraded'] or health['unknown'] or health['no_search']
            or (health['disabled'] and (health['healthy'] or not summary.get('disabled_layers')))
            or summary.get('attribution_version') != 'v2' or not summary['n_ok_rate_denominator']):
        lines.append("比较受限。请逐题核对检索条件、判定口径和有效样本。")
    else:
        lines.append("跨批比较需核对题集版本、方式、驱动、模型、运行配置及归因口径。")
    for title, key in [("题型", "by_category"), ("难度", "by_level")]:
        lines.extend(
            ["", "## 按" + title + "分类", "", "| 分组 | 验收通过率（分母） | 综合合格率（分母） |", "|---|---:|---:|"]
        )
        for name, group in summary[key].items():
            lines.append(
                f"| {md(name)} | {_rate(group['pass_rate'], group['n'])} | {_rate(group['ok_rate'], group['ok_rate_denominator'])} |"
            )
    lines.extend(["", "## 失败归因（一题可多因）", ""])
    counts = summary["defect_counts"]
    lines.extend([f"- {md(reason(k))}：{value}" for k, value in counts.items()] or ["无已归因的缺陷"])
    calibrated = summary.get("n_attribution_calibrated", 0)
    if calibrated:
        lines.append(f"\n按新版判定的 {calibrated} 题中，{summary['n_stripped_items']} 题已剔除悬空引用，"
                     f"共 {summary['n_stripped_refs']} 处。仅修正引用的通过题单列复核。")
    if calibrated < n:
        lines.append(f"\n其中 {n - calibrated} 题保留旧判定，无法单独统计已修正的引用。")
    lines.extend(["", "## 失败与待复核题附录", ""])
    for row in rows:
        if candidate(row):
            flags = []
            if row["ok"] is False:
                flags.append("不合格")
            if row["ok"] is None or row["review_required"]:
                flags.append("待复核")
            if row.get("stripped_count"):
                flags.append(f"已剔除 {row['stripped_count']} 处悬空引用")
            if row["execution_failure"]:
                flags.append("执行失败")
            reasons = '、'.join(reason(code) for code in defects(row['failure_types'], row.get('stripped_count')))
            lines.append(
                f"- {md(row['id'])} · {'、'.join(flags)} · {md(row['question'][:160])} · {md(reasons or '无已归因的缺陷')}"
            )
    if lines[-1] == "":
        lines.append("无")
    return "\n".join(lines) + "\n"


def with_analysis(markdown, analysis):
    if not analysis:
        return markdown
    return (
        markdown
        + "\n## 模型建议（仅供复盘）\n\n"
        + f"{md(analysis['provider'])} / {md(analysis['model'])} · {_date(analysis['created_at'])} · {analysis['sample_count']} 条样例\n\n"
        + "\n\n".join(
            f"{label}：{md(analysis[key])}"
            for label, key in [("结论", "conclusion"), ("失分点", "losses"), ("建议", "suggestions")]
        )
        + "\n"
    )
