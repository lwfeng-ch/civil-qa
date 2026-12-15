# -*- coding: utf-8 -*-
"""P-7 守卫：judge 元数据强制落盘 + `unadjudicable` 判定。

历史事实（2026-12-13 全量扫描 22 份 judge 产物）：
    meta.generator_model 缺失  22/22
    meta.swap=True        0/22
    meta.judge_b_model 非空 0/22
    cross_validation 非 null 0/22
    含任何 kappa 字段      0/22

后果：`conclusion_consistency = 0.7436` 被判 failed，但该数字建立在一份
「未记录生成模型、未做双位互换、未算 κ」的单一 judge 产物上——按项目自己的纪律
应判**不可裁决**，而不是 failed。本文件钉住修好后的三件事：

1. `run_conclusion_judge` 的产物 meta 必须含 `generator_model`；
2. 元数据不全时 `FinalVerdictReport.verdict()` 判 `unadjudicable`；
3. **不得破坏旧值域**：`not_met / incomplete(...) / all_passed` 的行为逐位不变。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 与既有 `tests/test_run_final_verdict.py` 同一导入路径（scripts 有 __init__ 或
# 走 sys.path 注入；用模块级 import 而不是 exec_module，避免 dataclass 在
# `__module__` 未注册时抛 AttributeError）。
from scripts import run_final_verdict as FV  # noqa: E402


def _row(metric="gold_cover_rate", measured=0.30, threshold=0.24, passed=True):
    return FV.VerdictRow(
        metric=metric,
        threshold=threshold,
        caliber="v1",
        scope="full_100",
        op=">=",
        measured=measured,
        passed=passed,
        attribution="test",
    )


# ---------------------------------------------------------------- 旧值域不得被破坏


def test_all_passed_unchanged():
    rep = FV.FinalVerdictReport(experiment_id="e", rows=[_row()])
    assert rep.verdict() == "all_passed"


def test_not_met_unchanged():
    rep = FV.FinalVerdictReport(experiment_id="e", rows=[_row(passed=False, measured=0.1)])
    assert rep.verdict() == "not_met"


def test_metric_missing_unchanged():
    rep = FV.FinalVerdictReport(experiment_id="e", rows=[_row(measured=None, passed=None)])
    assert rep.verdict() == "incomplete(metric_missing)"


def test_caliber_mismatch_unchanged():
    r = _row()
    object.__setattr__(r, "caliber_match", False)
    rep = FV.FinalVerdictReport(experiment_id="e", rows=[r])
    assert rep.verdict() == "incomplete(caliber_mismatch)"


def test_not_met_takes_priority_over_unadjudicable():
    """「有判据未达标」必须比「不可裁决」更优先——不能因元数据缺失掩盖真实未达标。"""
    rep = FV.FinalVerdictReport(
        experiment_id="e",
        rows=[_row(passed=False, measured=0.1)],
        meta={"judge_meta": {"generator_model": None, "swap": False, "kappa": None}},
    )
    assert rep.verdict() == "not_met"


# ---------------------------------------------------------------- 新值：unadjudicable


def test_unadjudicable_when_generator_model_missing():
    rep = FV.FinalVerdictReport(
        experiment_id="e",
        rows=[_row()],
        meta={"judge_meta": {"generator_model": None, "swap": True, "kappa": 0.86}},
    )
    assert rep.judge_meta_gaps() == ["generator_model"]
    assert rep.verdict() == "unadjudicable"


def test_unadjudicable_when_swap_missing():
    rep = FV.FinalVerdictReport(
        experiment_id="e",
        rows=[_row()],
        meta={"judge_meta": {"generator_model": "gemini-x", "swap": False, "kappa": 0.86}},
    )
    assert "swap" in rep.judge_meta_gaps()
    assert rep.verdict() == "unadjudicable"


def test_unadjudicable_when_kappa_missing():
    rep = FV.FinalVerdictReport(
        experiment_id="e",
        rows=[_row()],
        meta={"judge_meta": {"generator_model": "gemini-x", "swap": True, "kappa": None}},
    )
    assert "kappa" in rep.judge_meta_gaps()
    assert rep.verdict() == "unadjudicable"


def test_adjudicable_when_all_three_present():
    rep = FV.FinalVerdictReport(
        experiment_id="e",
        rows=[_row()],
        meta={"judge_meta": {"generator_model": "gemini-x", "swap": True, "kappa": 0.86}},
    )
    assert rep.judge_meta_gaps() == []
    assert rep.verdict() == "all_passed"


def test_no_judge_meta_keeps_old_behaviour():
    """未提供 judge 元数据（老产物 / 无 judge 的实验）时，行为必须与改动前完全一致。"""
    rep = FV.FinalVerdictReport(experiment_id="e", rows=[_row()])
    assert rep.judge_meta_gaps() == []
    assert rep.verdict() == "all_passed"


def test_to_dict_exposes_new_fields():
    rep = FV.FinalVerdictReport(
        experiment_id="e",
        rows=[_row()],
        meta={"judge_meta": {"generator_model": None, "swap": True, "kappa": 0.86}},
    )
    d = rep.to_dict()
    assert d["summary"]["n_unadjudicable"] == 0
    assert d["summary"]["judge_meta_missing"] == ["generator_model"]
    assert d["summary"]["verdict"] == "unadjudicable"


# ---------------------------------------------------------------- judge 侧：generator_model 必须落盘


def test_judge_script_writes_generator_model():
    """静态守卫：`run_conclusion_judge.py` 的 meta 必须写 `generator_model`。

    这里用源码检查而不是跑批（跑批需 API 额度）。它只钉「字段存在且被赋值」，
    不钉取值——取值的正确性由 `--generator-model`/`CIVIL_QA_MODEL` 的既有测试覆盖。
    """
    src = (ROOT / "scripts" / "run_conclusion_judge.py").read_text(encoding="utf-8")
    assert '"generator_model":' in src, "meta 必须写入 generator_model（P-7）"
    # 且必须是变量而不是硬编码 None
    assert '"generator_model": generator_model or None' in src
    # generator_model 必须在跑批前求值（不能被 B 臂分支独占）
    assert src.count("generator_model = args.generator_model or") == 1


def test_judge_script_records_same_as_generator():
    src = (ROOT / "scripts" / "run_conclusion_judge.py").read_text(encoding="utf-8")
    assert "judge_same_as_generator" in src
