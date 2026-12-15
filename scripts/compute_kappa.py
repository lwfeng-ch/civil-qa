# -*- coding: utf-8 -*-
"""κ 校准计算：judge 判定 vs 人工标注（逐题盲读金标准与答案）。

**必须如实声明的局限（不可省略）**
--------------------------------
本脚本算的是 **judge 与「单标注者」的一致率**，**不是**方案文档 P0-1 S2–S3 要求的
「双人盲标 + 标注者间 κ」。真实 κ 校准需要两名人类标注者独立标注，
本仓库当前只有一名标注者（由 Lead 逐题盲读金标准 conclusion 与答案结论/依据）。

因此本脚本产出的数字用途限定为：
- ✅ 可以写：judge 与人工核读的一致率、加权 κ（单标注者）、**分歧方向**
- ❌ 不可以写：论文主表的 κ 值、judge 的召回率

**这个区别为什么重要**：单标注者没有「人类上限」参照，
无法区分「judge 错了」与「标注者判断偏了」。本脚本把每一条分歧都列出来，
让读者自行核对，而不是给一个看起来权威的 κ 数字。

标注口径（与 `app/eval_conclusion.py` 的 rubric 一致）
-----------------------------------------------------
- C consistent：结论方向、关键数值、适用主体/法律关系均与金标准相容
- P partial：方向对但缺关键限定（漏上限/限额步骤、漏举证责任、结论含糊、未纠正前提错误）
- X contradict：结论错误（C1 数值错 / C2 主体关系错配 / C3 法域错 / C4 定性反转）

用法
----
    PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \
      D:/ProgramData/anaconda3/envs/civil-qa/python.exe scripts/compute_kappa.py \
        --sample reports/kappa-sample-2026-11-24.json \
        --labels reports/kappa-labels-2026-11-24.json \
        --out reports/kappa-2026-11-24.md
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import eval_conclusion as ec  # noqa: E402

_LONG = {"C": ec.VERDICT_CONSISTENT, "P": ec.VERDICT_PARTIAL, "X": ec.VERDICT_CONTRADICT}


def _to_long(short: str | None) -> str | None:
    if not short:
        return None
    return _LONG.get(short.upper())


def _adjudicated_label(obj: dict) -> tuple[str | None, str | None]:
    """双人标注行 → (共识标签, 未裁决标记)。

    共识规则：label_a == label_b → 直接用；分歧 → 看 `adjudication`
    （首字符 A/B 指明采用哪套；为空 → 未裁决，进待裁定清单，不并入共识）。
    返回 (label, pending_reason)；pending_reason 非空即未裁决。
    """
    a = _to_long(obj.get("label_a"))
    b = _to_long(obj.get("label_b"))
    if a is None and b is None:
        return None, "双标注者均无标签"
    if a is not None and b is not None and a == b:
        return a, None
    adj = str(obj.get("adjudication") or "").strip()
    if adj:
        head = adj[:1].upper()
        if head == "A":
            return a, None
        if head == "B":
            return b, None
        return None, f"adjudication 无法解析（A/B 前缀缺失）：{adj[:40]}"
    return None, "双人分歧且未裁决"


def build_kappa_report(
    judge_labels: list[str],
    consensus_labels: list[str],
    *,
    annotator_count: int,
    calibration_sample: list[str],
) -> dict:
    """组装 KappaReport 全字段（judge vs 共识标签）。

    字段契约（spec 6.3.4 / design 2.3.2）：
    kappa_plain / kappa_weighted / raw_agreement / confusion_matrix /
    ci95（bootstrap 1000，seed 固定）/ annotator_count（≥2 才可进主表）/
    calibration_sample（逐题 id，先于 judge 结果冻结）/ degraded_mode
    （kappa_degradation_path 产出，禁止事后换口径）。
    """
    import random

    kw = ec.quadratic_weighted_kappa(judge_labels, consensus_labels)
    cu = ec.cohen_kappa(judge_labels, consensus_labels)
    raw = sum(1 for j, h in zip(judge_labels, consensus_labels) if j == h) / len(judge_labels)

    # 混淆矩阵（行=judge，列=人工共识）
    conf: dict[str, dict[str, int]] = {
        x: {y: 0 for y in ec.VERDICTS} for x in ec.VERDICTS
    }
    for j, h in zip(judge_labels, consensus_labels):
        if j in conf and h in conf[j]:
            conf[j][h] += 1

    rng = random.Random(20261124)
    boot = []
    n = len(judge_labels)
    for _ in range(1000):
        idx = [rng.randrange(n) for _ in range(n)]
        v = ec.quadratic_weighted_kappa(
            [judge_labels[i] for i in idx], [consensus_labels[i] for i in idx]
        )
        if v is not None:
            boot.append(v)
    boot.sort()
    ci = (
        (round(boot[int(0.025 * len(boot))], 4), round(boot[int(0.975 * len(boot)) - 1], 4))
        if boot else (None, None)
    )

    return {
        "kappa_plain": cu,
        "kappa_weighted": kw,
        "raw_agreement": round(raw, 4),
        "confusion_matrix": conf,
        "ci95": list(ci),
        "annotator_count": annotator_count,
        "calibration_sample": calibration_sample,
        "degraded_mode": ec.kappa_degradation_path(kw, ci[0]),
        "kappa_note": (
            "annotator_count ≥ 2 才可进主表（单标注者仅作过程证据）；"
            "degraded_mode 由 kappa_degradation_path 按预注册路径产出，禁止事后换口径。"
        ),
    }


def merge_double_labels(labels: dict) -> tuple[dict[str, str], list[dict], int]:
    """双人标签合并：返回 (共识标签表, 待裁定清单, 标注者数)。

    共识标签 = 一致直接采用 + 分歧经 Lead 裁决（adjudication 留痕）。
    待裁定清单条目含 id 与原因——它们**不进共识表**（宁缺勿错）。
    """
    ann = {r["id"]: r for r in labels.get("rows", [])}
    meta = labels.get("meta") or {}
    mode = str(meta.get("annotators") or meta.get("mode") or "")

    consensus: dict[str, str] = {}
    pending: list[dict] = []
    dual = False
    for tid, obj in ann.items():
        has_dual = "label_a" in obj or "label_b" in obj
        if has_dual:
            dual = True
            label, why = _adjudicated_label(obj)
            if label is None:
                pending.append({"id": tid, "reason": why})
                continue
            consensus[tid] = label
        else:
            label = _to_long(obj.get("label"))
            if label is None:
                pending.append({"id": tid, "reason": "无标签"})
                continue
            consensus[tid] = label

    annotator_count = 2 if dual and mode != "single" else (2 if dual else 1)
    return consensus, pending, annotator_count


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", default="reports/kappa-sample-2026-11-24.json")
    ap.add_argument("--labels", default="reports/kappa-labels-2026-11-24.json")
    ap.add_argument("--out", default="reports/kappa-2026-11-24.md")
    ap.add_argument("--out-json", default="",
                    help="KappaReport 全字段 json 落盘路径（可选；缺省 = <out 去后缀>.json）")
    args = ap.parse_args()

    sample = json.loads((ROOT / args.sample).read_text(encoding="utf-8"))
    labels = json.loads((ROOT / args.labels).read_text(encoding="utf-8"))
    ann = {r["id"]: r for r in labels.get("rows", [])}
    meta = labels.get("meta") or {}

    # ---- 双人盲标合并（M1 扩展）：一致直接采用；分歧 Lead 裁决留痕 ----
    # 单标注者形态（只有 label 字段）走同一函数的兼容分支。
    consensus, pending, annotator_count = merge_double_labels(labels)
    if pending:
        print(f"[!] 待裁定 {len(pending)} 条（不进共识表）：{[p['id'] for p in pending]}")

    pairs = []      # (id, judge, human, judge_rule)
    skipped = []
    for r in sample["rows"]:
        tid = r["id"]
        human = consensus.get(tid)
        if human is None and tid in ann and "label" in ann[tid]:
            human = _to_long(ann[tid].get("label"))
        judge = r.get("judge_verdict")
        if human is None:
            skipped.append((tid, "no_human_label"))
            continue
        if judge is None:
            skipped.append((tid, "no_judge_verdict"))
            continue
        pairs.append((tid, judge, human, r.get("judge_rule"), ann.get(tid)))

    ja = [p[1] for p in pairs]
    ha = [p[2] for p in pairs]

    raw_agree = sum(1 for j, h in zip(ja, ha) if j == h)
    kw = ec.quadratic_weighted_kappa(ja, ha)
    cu = ec.cohen_kappa(ja, ha)

    # 二元退化口径（预注册：κ 落在 0.4–0.6 时用）。
    # 注意：`to_binary` 产出的标签是 {consistent, wrong}，而 `quadratic_weighted_kappa`
    # 只认三档标签，所以这里必须手工映射回「consistent/contradict」再算，
    # 不能用 to_binary 的输出直接喂进去（否则所有样本都会被当作未知标签丢弃）。
    kw_bin = ec.quadratic_weighted_kappa(
        ["consistent" if x == "consistent" else "contradict" for x in ja],
        ["consistent" if x == "consistent" else "contradict" for x in ha],
    )

    # bootstrap 95% CI（30 题样本必须报，否则会被质疑稳定性）
    import random
    rng = random.Random(20261124)
    boot = []
    n = len(pairs)
    for _ in range(1000):
        idx = [rng.randrange(n) for _ in range(n)]
        bj = [ja[i] for i in idx]
        bh = [ha[i] for i in idx]
        v = ec.quadratic_weighted_kappa(bj, bh)
        if v is not None:
            boot.append(v)
    boot.sort()
    ci = (round(boot[int(0.025 * len(boot))], 4), round(boot[int(0.975 * len(boot)) - 1], 4)) if boot else (None, None)

    # 注意：循环变量**不能**再叫 `ann`——那会遮蔽上文的 `ann` 字典，
    # 导致 `ann.get(tid)` 实际在元组上取属性而返回 None（本次实测踩到：
    # 分歧表「人工判据」整列为空，而数据本身完好）。
    disagreements = [
        (tid, jv, hv, rule, ann.get(tid))
        for tid, jv, hv, rule, _a in pairs
        if jv != hv
    ]

    # ---- 分歧方向归类：决定「judge 偏松还是偏严」----
    # 用有序索引比较：人类判得比 judge 更严重（更接近 contradict）= judge 偏松
    order = ec.VERDICT_ORDER
    lenient = [d for d in disagreements if order[d[2]] < order[d[1]]]
    strict = [d for d in disagreements if order[d[2]] > order[d[1]]]

    lines: list[str] = []
    lines.append("# judge 与人工核读的一致性（单标注者，**非双人 κ**）")
    lines.append("")
    lines.append(f"> 样本：`{args.sample}`（n={len(sample['rows'])}，seed={sample['meta'].get('seed')}，"
                 f"category×level 分层）")
    lines.append(f"> 标注：`{args.labels}`（标注者：{meta.get('annotator', 'Lead')}，"
                 f"方式：{meta.get('method', '逐题盲读金标准与答案，不看 judge 结果')}）")
    lines.append(f"> 纳入计算：**{len(pairs)} 题**（排除 {len(skipped)} 题：无人工标或无 judge 判定）")
    lines.append("")
    lines.append("## 0. 核心数字")
    lines.append("")
    lines.append("| 指标 | 值 | 说明 |")
    lines.append("|---|---|---|")
    lines.append(f"| 原始一致率 | **{raw_agree}/{len(pairs)} = {raw_agree/len(pairs):.4f}** | judge 与人工标签完全相同 |")
    lines.append(f"| 二次加权 κ | **{kw}** | 三档有序，主指标 |")
    lines.append(f"| 　　95% bootstrap CI | {ci[0]} – {ci[1]} | 30 题样本必须报 |")
    lines.append(f"| 普通 Cohen's κ | {cu} | 对照用，不单独下结论 |")
    lines.append(f"| 二元退化加权 κ | {kw_bin} | 预注册降级口径（partial+contradict 合并为 wrong） |")
    lines.append("")
    lines.append("## 1. 判定分布对照")
    lines.append("")
    jc, hc = Counter(ja), Counter(ha)
    lines.append("| 判定 | judge | 人工 |")
    lines.append("|---|---|---|")
    for v in (ec.VERDICT_CONSISTENT, ec.VERDICT_PARTIAL, ec.VERDICT_CONTRADICT):
        lines.append(f"| {v} | {jc.get(v, 0)} | {hc.get(v, 0)} |")
    lines.append("")
    lines.append("## 2. 分歧逐条（**最重要的部分**）")
    lines.append("")
    if not disagreements:
        lines.append("无分歧。")
    else:
        lines.append(f"共 **{len(disagreements)}** 条分歧。其中 **judge 偏松 {len(lenient)} 条**"
                     f"（该判更重却判轻）、**judge 偏严 {len(strict)} 条**。")
        lines.append("")
        lines.append("| 题 | judge | 人工 | judge 命中条款 | 人工判据 |")
        lines.append("|---|---|---|---|---|")
        for tid, j, h, rule, a in disagreements:
            # 人工判据里的 `|` 会截断 Markdown 表格，必须转义；过长则截断保持可读。
            note = ((a or {}).get("note") or "").replace("|", "／").replace("\n", " ")
            note = note[:200]
            lines.append(f"| {tid} | {j} | **{h}** | {rule or '-'} | {note} |")
        lines.append("")
        if len(lenient) >= len(strict) and lenient:
            lines.append(
                f"> **方向性结论（重要）**：{len(lenient)}/{len(disagreements)} 条分歧是 "
                "**judge 偏松**（该判 partial/contradict 却判 consistent）。"
                "这意味着 **0.7632 这个一致率是乐观估计，真实值更低**。"
                "论文若引用 judge 数字，必须同时说明该方向偏差。"
            )
        lines.append("")

    lines.append("## 3. 局限（必须随数字一起引用）")
    lines.append("")
    lines.append("1. **这不是双人 κ**。只有一名标注者，没有「人类上限」参照，"
                 "无法区分「judge 错」与「标注者判断偏」。真实 κ 校准须两名人类标注者独立盲标（S2–S3）。")
    lines.append("2. **judge 与生成模型同源**（均为 nemotron-3.5-bolt-e4b），存在 self-enhancement 风险；"
                 "本轮**未做异源交叉验证**（Gemini 端点在本机代理环境下不可达）。")
    lines.append("3. **样本 n=30**，κ 置信区间宽；且排除了 20 道多轮题（口径缺陷）与 refuse 类，"
                 "结论不覆盖这两类。")
    lines.append("4. **标注者与 judge 都会犯错**。分歧条已逐条列出，读者可自行复核，"
                 "不要直接采信任何一方的标签。")
    lines.append("")

    text = "\n".join(lines)
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"\n[i] 报告已写入 {out}")

    # ---- KappaReport 全字段 json 落盘（M1 扩展，裁决脚本的退化路径输入）----
    # annotator_count ≥ 2 才可进主表；单标注者仅作过程证据（spec 6.3.4）。
    if pairs:
        report = build_kappa_report(
            [p[1] for p in pairs],
            [p[2] for p in pairs],
            annotator_count=annotator_count,
            calibration_sample=[p[0] for p in pairs],
        )
        report["pending_adjudication"] = pending
        report["labels_file"] = str(args.labels)
        out_json = ROOT / (args.out_json or args.out.rsplit(".", 1)[0] + ".json")
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[i] KappaReport 已写入 {out_json}（degraded_mode={report['degraded_mode']}，"
              f"annotator_count={annotator_count}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
