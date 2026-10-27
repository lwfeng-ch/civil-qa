"""评测门禁的契约。

三个必须成立的性质（都对应旧版真实踩过的坑）：
1. **未经人工确认的基线必须被拒绝**——自动生成的基线等于「现状」，挡不住回归；
2. **题数不一致必须被拒绝**——按题数容差在换了评测集后毫无意义；
3. **子集不能通过门禁**——`--limit` 跑 3 题就宣称「通过」是最危险的假绿。

用 `--approve --by` 生成基线是显式动作，测试里用临时文件做的基线，
绝不写 `data/eval/baseline.json`（那是需要人工核对的产物）。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "eval_gate.py"
SMALL_SET = ROOT / "data" / "eval" / "questions.jsonl"  # 12 题，跑得快


def _run(*args: str):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )


@pytest.fixture
def baseline(tmp_path):
    return tmp_path / "baseline.json"


def test_missing_baseline_is_rejected(baseline):
    r = _run("--set", str(SMALL_SET), "--baseline", str(baseline))
    assert r.returncode == 1
    assert "基线文件不存在" in r.stdout
    assert "--approve" in r.stdout


def test_unapproved_baseline_is_rejected(baseline):
    """没有 approved_by 的基线（旧格式）必须被拒——这正是旧版的问题。"""
    baseline.write_text(json.dumps({"n": 12, "completion_rate": 1.0}), encoding="utf-8")
    r = _run("--set", str(SMALL_SET), "--baseline", str(baseline))
    assert r.returncode == 1
    assert "未经人工确认" in r.stdout


def test_approve_requires_author(baseline):
    r = _run("--set", str(SMALL_SET), "--baseline", str(baseline), "--approve")
    assert r.returncode == 2
    assert "必须配合 --by" in r.stdout


def test_approve_then_pass(baseline):
    r1 = _run("--set", str(SMALL_SET), "--baseline", str(baseline), "--approve", "--by", "测试确认人")
    assert r1.returncode == 0, r1.stdout + r1.stderr
    info = json.loads(baseline.read_text(encoding="utf-8"))
    assert info["approved_by"] == "测试确认人"
    assert info["n"] == 12
    assert "approved_at" in info

    r2 = _run("--set", str(SMALL_SET), "--baseline", str(baseline))
    assert r2.returncode == 0, r2.stdout + r2.stderr
    assert "通过" in r2.stdout


def test_mismatched_n_is_rejected(baseline):
    """基线声称 100 题，这次只有 12 题 → 必须拒绝，不能静默通过。"""
    baseline.write_text(
        json.dumps(
            {
                "approved_by": "x",
                "approved_at": "2026-01-01",
                "n": 100,
                "completion_rate": 0.9,
                "overall_ok_rate": 0.8,
                "citation_recall": 0.7,
            }
        ),
        encoding="utf-8",
    )
    r = _run("--set", str(SMALL_SET), "--baseline", str(baseline))
    assert r.returncode == 1
    assert "题数" in r.stdout


def test_regression_below_floor_is_caught(baseline):
    """把基线抬到不可能达到的水平，门禁必须失败。"""
    baseline.write_text(
        json.dumps(
            {
                "approved_by": "x",
                "approved_at": "2026-01-01",
                "n": 12,
                "completion_rate": 1.0,
                "overall_ok_rate": 1.0,
                "citation_recall": 1.0,
            }
        ),
        encoding="utf-8",
    )
    r = _run("--set", str(SMALL_SET), "--baseline", str(baseline))
    assert r.returncode == 1
    assert "回归失败" in r.stdout
    # 必须指明是哪个指标、差多少，否则无法定位
    assert "completion_rate" in r.stdout or "citation_recall" in r.stdout


def test_real_baseline_is_human_approved():
    """仓库里的基线必须带确认人信息；这条防止有人提交自举基线。"""
    p = ROOT / "data" / "eval" / "baseline.json"
    if not p.exists():
        pytest.skip("尚未生成正式基线")
    info = json.loads(p.read_text(encoding="utf-8"))
    assert info.get("approved_by"), "基线缺少 approved_by——不允许提交自动生成的基线"
    assert info.get("approved_at")
    assert int(info.get("n", 0)) >= 100, "正式基线应基于 100 题集，而不是 12 题小样本"
