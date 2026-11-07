"""双模式对照脚本的契约。

最需要守住的是「报告不能撒谎」：
1. 自检模式（fake 模型）的报告必须自带警告——它的结论方向是反的；
2. 主表必须同时给出成本（token/耗时）与收益（完成率），
   只报收益不报成本，等于替架构选择做单方面辩护。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "compare_modes.py"

sys.path.insert(0, str(ROOT))
from scripts.compare_modes import to_markdown  # noqa: E402


def _fake_result(selftest: bool = False) -> dict:
    base = {
        "completion_rate": 0.8,
        "overall_ok_rate": 0.7,
        "citation_precision": 0.5,
        "citation_recall": 0.4,
        "key_point_rate": 0.3,
        "refusal_accuracy": 0.9,
        "must_not_hits": 2,
        "avg_rounds": 3.2,
        "avg_elapsed": 40.0,
        "avg_tokens": 9000,
        "errors": 0,
        "by_category": {
            "cross": {"n": 8, "pass_rate": 0.75, "ok_rate": 0.7, "citation_precision": 0.4,
                      "citation_recall": 0.3, "key_point_rate": 0.2, "must_not_hit": 1},
        },
    }
    pipe = dict(base)
    pipe.update({"avg_rounds": 2.0, "avg_elapsed": 20.0, "avg_tokens": 4000, "completion_rate": 0.7})
    pipe["by_category"] = {"cross": {**base["by_category"]["cross"], "pass_rate": 0.5}}
    out = {"loop": {"summary": base}, "pipeline": {"summary": pipe}}
    if selftest:
        out["_selftest"] = True
    return out


def test_report_contains_cost_and_benefit():
    md = to_markdown(_fake_result(), 100, "2026-10-27")
    assert "成本与收益" in md
    # 成本维度必须出现，否则等于替 Loop 单方面辩护
    assert "Token" in md and "耗时" in md
    assert "完成率" in md
    assert "2.25" in md  # 9000 / 4000


def test_selftest_report_is_marked_unusable():
    md = to_markdown(_fake_result(selftest=True), 8, "2026-10-27")
    assert "不可作为实验结论引用" in md
    assert "no_progress" in md  # 解释清差异来自假模型


def test_normal_report_has_no_selftest_warning():
    md = to_markdown(_fake_result(selftest=False), 100, "2026-10-27")
    assert "不可作为实验结论引用" not in md


def test_category_table_present():
    md = to_markdown(_fake_result(), 100, "2026-10-27")
    assert "分题型完成率" in md
    assert "cross" in md


def test_script_runs_offline(tmp_path):
    """端到端：脚本能用 fake 模式跑通并产出两份文件。"""
    out = tmp_path / "cmp.json"
    r = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--limit",
            "3",
            "--mode",
            "fake",
            "--out",
            str(out),
            "--date",
            "2026-10-27",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        env={**__import__("os").environ, "CIVIL_QA_OFFLINE": "1", "CIVIL_QA_OBS": "0"},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert out.exists()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data.get("_selftest") is True
    assert "loop" in data and "pipeline" in data
    md = out.with_suffix(".md")
    assert md.exists()
    assert "不可作为实验结论引用" in md.read_text(encoding="utf-8")

# 本模块整体依赖真实语料索引与语料库（`data/index/*` 被 gitignore，可由
# `python -m app.cli ingest` 重建）：干净克隆里缺 articles.jsonl / corpus.db，
# 走检索或条文查询的用例会抛 FileNotFoundError / sqlite3.OperationalError。
# 那不是「契约被破坏」而是「环境缺前置」——契约违规必须红，环境缺前置应 skip。
# 故整模块声明 index_ready：无索引时 skip，有索引时照常全跑（本地与 CI 一致）。
import pytest
pytestmark = pytest.mark.usefixtures("index_ready")
