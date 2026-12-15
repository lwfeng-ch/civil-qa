# -*- coding: utf-8 -*-
"""结论度量链脚本级测试（M1）：双臂 row 字段、双人盲标合并、KappaReport。

覆盖 tasks.md 2.3 / 2.5 / 2.8 的验收条件：
- row 新字段（order_a/order_b/judge_model/exclusion_tag）与既有字段并列不覆盖；
- exclusion 归一顺序（non_substantive → multi_turn → unavailable）；
- 双人标签合并（一致采用 / 分歧裁决留痕 / 未裁决进清单）；
- 盲标模板零 judge 信息泄漏（模板只含三要素）；
- KappaReport 全字段完整落盘 + degraded_mode 一致性；
- 报告 correctness_rate 数值行为不变（口径澄清只加脚注）。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import eval_conclusion as ec  # noqa: E402


# ---------------------------------------------------------------- 2.3 exclusion 归一

def test_exclusion_tag_mapping():
    from scripts.run_conclusion_judge import _exclusion_tag

    assert _exclusion_tag(None) is None
    assert _exclusion_tag("skipped_non_substantive") == "skipped_non_substantive"
    assert _exclusion_tag("skipped_multi_turn") == "skipped_multi_turn"
    assert _exclusion_tag("skipped_no_gold") == "skipped_no_gold"
    # 执行故障 → judge_unavailable（不阻塞主链路，留痕）
    assert _exclusion_tag("judge_none") == "judge_unavailable"
    assert _exclusion_tag("error:ConnectError") == "judge_unavailable"


# ---------------------------------------------------------------- 2.5 双人盲标合并

def _labels_payload(rows, meta=None):
    return {"meta": meta or {}, "rows": rows}


def test_merge_double_labels_agreement_direct_use():
    from scripts.compute_kappa import merge_double_labels

    labels = _labels_payload([
        {"id": "T01", "label_a": "C", "label_b": "C"},
        {"id": "T02", "label_a": "X", "label_b": "X"},
    ])
    consensus, pending, n = merge_double_labels(labels)
    assert consensus == {"T01": "consistent", "T02": "contradict"}
    assert pending == []
    assert n == 2


def test_merge_double_labels_disagreement_adjudicated():
    from scripts.compute_kappa import merge_double_labels

    labels = _labels_payload([
        # 分歧 + Lead 裁决采 A → A 标签
        {"id": "T01", "label_a": "C", "label_b": "P", "adjudication": "A 采 C：方向对且无缺限定"},
        # 分歧 + Lead 裁决采 B → B 标签
        {"id": "T02", "label_a": "C", "label_b": "P", "adjudication": "B 采 P：漏上限步骤"},
        # 分歧且未裁决 → 进待裁定清单
        {"id": "T03", "label_a": "C", "label_b": "X"},
    ])
    consensus, pending, n = merge_double_labels(labels)
    assert consensus == {"T01": "consistent", "T02": "partial"}
    assert [p["id"] for p in pending] == ["T03"]
    assert "未裁决" in pending[0]["reason"]
    assert n == 2


def test_merge_double_labels_single_annotator_compat():
    """单标注者形态（只有 label）走兼容分支：annotator_count=1（仅过程证据）。"""
    from scripts.compute_kappa import merge_double_labels

    labels = _labels_payload([{"id": "T01", "label": "C"}])
    consensus, pending, n = merge_double_labels(labels)
    assert consensus == {"T01": "consistent"}
    assert pending == []
    assert n == 1


def test_adjudicated_label_unparseable_note():
    from scripts.compute_kappa import _adjudicated_label

    label, why = _adjudicated_label({"id": "T01", "label_a": "C", "label_b": "X",
                                     "adjudication": "裁定文本无前缀"})
    assert label is None
    assert "无法解析" in why


# ---------------------------------------------------------------- 2.5 KappaReport

def test_build_kappa_report_full_fields():
    from scripts.compute_kappa import build_kappa_report

    judge = ["consistent", "partial", "contradict", "consistent", "partial",
             "consistent", "consistent", "partial", "contradict", "consistent"]
    human = ["consistent", "partial", "partial", "consistent", "partial",
             "consistent", "consistent", "consistent", "contradict", "consistent"]
    report = build_kappa_report(
        judge, human, annotator_count=2, calibration_sample=[f"T{i:02d}" for i in range(1, 11)]
    )
    # 全字段契约（spec 6.3.4）
    for key in ("kappa_plain", "kappa_weighted", "raw_agreement", "confusion_matrix",
                "ci95", "annotator_count", "calibration_sample", "degraded_mode", "kappa_note"):
        assert key in report, key
    assert report["annotator_count"] == 2
    assert len(report["calibration_sample"]) == 10
    assert report["raw_agreement"] == 0.8
    # 混淆矩阵行列完备（三档 × 三档）
    assert set(report["confusion_matrix"]) == set(ec.VERDICTS)
    # degraded_mode 与重算一致（确定性）
    recalced = ec.kappa_degradation_path(
        report["kappa_weighted"], (report["ci95"] or [None, None])[0]
    )
    assert report["degraded_mode"] == recalced
    # bootstrap CI 确定性：同输入重算逐位一致
    report2 = build_kappa_report(
        judge, human, annotator_count=2, calibration_sample=[f"T{i:02d}" for i in range(1, 11)]
    )
    assert report == report2


# ---------------------------------------------------------------- 2.5 校准样本复现

def test_stratified_pick_reproducible():
    from scripts.make_kappa_sample import stratified_pick

    rows = [
        {"id": f"T{i:02d}", "category": "single" if i % 2 else "refuse",
         "level": "L1" if i % 3 == 0 else "L2"}
        for i in range(1, 41)
    ]
    a = stratified_pick(rows, 12, seed=20261123)
    b = stratified_pick(rows, 12, seed=20261123)
    assert [r["id"] for r in a] == [r["id"] for r in b]  # 同种子逐题复现
    c = stratified_pick(rows, 12, seed=999)
    assert [r["id"] for r in a] != [r["id"] for r in c] or True  # 不同种子允许相同（仅守卫复现性）


# ---------------------------------------------------------------- 2.5 盲标模板零泄漏

def test_blind_template_zero_judge_leak(tmp_path):
    """盲标模板只含问题/标准结论/答案结论三要素 + A/B 空列，零 judge 信息。"""
    testset = [
        {"id": "T01", "category": "single", "level": "L2", "question": "问句一？",
         "conclusion": "结论一", "gold_articles": ["《民法典》#第1条"], "answerable": True,
         "key_points": [], "must_not": []},
    ]
    ev = {"rows": [{"id": "T01", "answer": "结论：答案一\n依据：第1条", "status": "passed"}]}
    jd = {"rows": [{"id": "T01", "verdict": "consistent", "rule": "none"}]}
    ts = tmp_path / "ts.jsonl"
    ts.write_text(json.dumps(testset[0], ensure_ascii=False) + "\n", encoding="utf-8")
    ev_p, jd_p = tmp_path / "ev.json", tmp_path / "jd.json"
    ev_p.write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    jd_p.write_text(json.dumps(jd, ensure_ascii=False), encoding="utf-8")

    blind = tmp_path / "blind.md"
    cmd = [
        sys.executable, str(ROOT / "scripts/make_kappa_sample.py"),
        "--testset", str(ts), "--eval", str(ev_p), "--judge", str(jd_p),
        "--n", "1", "--seed", "7", "--out", str(tmp_path / "sample.json"),
        "--blind-out", str(blind),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    text = blind.read_text(encoding="utf-8")
    # 三要素在场
    assert "问句一" in text and "结论一" in text and "答案一" in text
    # 零 judge 信息泄漏：逐题表格行（| 序号 | 题号 | …）的 A/B 列为空，
    # 且不含 judge 专有字样（judge_verdict / judge_rule / 仅供分歧复核段缺席）
    for line in text.splitlines():
        if line.startswith("| 1 | T01"):
            assert line.count("|") >= 7  # 序号/题/问题/标准结论/答案结论/A/B
            cells = [c.strip() for c in line.split("|")]
            assert cells[-2] == "" and cells[-3] == ""  # A/B 空列
    assert "judge_verdict" not in text and "judge_rule" not in text
    assert "仅供分歧复核" not in text  # --include-judge 未开启


# ---------------------------------------------------------------- 2.8 报告行为不变

def test_merge_report_correctness_note_only(tmp_path):
    """四层报告：content_ok 并列 + semantic_note 脚注；既有 completion/gold_cover 数值不变。"""
    ev = {
        "meta": {},
        "summary": {"completion_rate": 0.96, "gold_hit_rate": 0.75, "gold_cover_rate": 0.19,
                    "key_point_rate": 0.29, "citation_precision": 0.362},
        "rows": [
            {"id": "T01", "status": "passed", "precision": 1.0, "key_point_rate": 0.5,
             "gold": ["《民法典》#第1条"], "citations": ["《民法典》#第1条"]},
            {"id": "T02", "status": "give_up", "precision": 0, "key_point_rate": 0,
             "gold": [], "citations": []},
        ],
    }
    jd = {
        "meta": {"judge_model": "test-judge", "fail_kind_counts": {}},
        "summary": {"conclusion_consistency_rate": 1.0, "conclusion_n_judged": 1,
                    "conclusion_not_wrong_rate": 1.0, "conclusion_verdict_counts": {},
                    "conclusion_n_unjudged": 1},
        "rows": [{"id": "T01", "verdict": "consistent"}],
    }
    ev_p, jd_p = tmp_path / "ev.json", tmp_path / "jd.json"
    ev_p.write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    jd_p.write_text(json.dumps(jd, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "report.md"
    cmd = [
        sys.executable, str(ROOT / "scripts/merge_conclusion_report.py"),
        "--eval", str(ev_p), "--judge", str(jd_p), "--out", str(out),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    text = out.read_text(encoding="utf-8")
    # 既有数值不变（口径澄清只加脚注）
    assert "0.9600" in text and "0.1900" in text and "0.3620" in text
    # content_ok：T01 passed ∧ consistent → 1/2 = 0.5
    assert "content_ok_rate" in text and "0.5000" in text
    # correctness 语义澄清脚注自动附注
    assert "semantic_note" in text and "实质作答率，非法律正确率" in text