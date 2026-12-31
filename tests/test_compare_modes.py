"""双模式对照脚本的契约。

最需要守住的是「报告不能撒谎」：
1. 自检模式（fake 模型）的报告必须自带警告，模拟输出不能证明编排收益；
2. 主表必须同时给出成本（token/耗时）与收益（完成率），
   只报收益不报成本，等于替架构选择做单方面辩护。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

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


def test_report_shows_cost_and_benefit():
    """主表必须成本与收益并列、并给出分题型表——只报收益等于替 Loop 单方面辩护。"""
    md = to_markdown(_fake_result(), 100, "2026-10-27")
    assert "成本与收益" in md
    assert "Token" in md and "耗时" in md and "完成率" in md
    assert "2.25" in md  # 9000 / 4000
    assert "分题型完成率" in md and "cross" in md


def test_report_distinguishes_zero_missing_and_legacy_health():
    data = _fake_result()
    for label in ("loop", "pipeline"):
        summary = data[label]["summary"]
        summary["by_category"]["cross"]["pass_rate"] = 0.0
        summary["retrieval_degrade"] = {"verdict": "clean", "n_items": 8, "n_degraded_items": 0}
    md = to_markdown(data, 8, "2026-12-28")
    assert "| cross | 8 | 0.0000 | 0.0000 | +0.00pp |" in md
    assert "题末快照" in md and "不可用于论文结论" in md
    data["loop"]["summary"]["by_category"]["cross"]["pass_rate"] = None
    assert "| cross | 8 | 0.0000 | — | — |" in to_markdown(data, 8, "2026-12-28")


def test_comparison_retains_search_events_across_turns(tmp_path, monkeypatch):
    from app import eval as evaluator
    from scripts import compare_modes, run_eval

    healthy = dict(vector_active=True, vector_reason=None, rerank_active=True, rerank_reason=None, degraded=False)
    items = [
        dict(id="multi", turns=["first", "second"]),
        dict(id="incomplete", question="missing"),
        dict(id="none", question="no_search"),
        dict(id="ok", question="success"),
    ]

    def run(question, on_event, **kwargs):
        if question == "first":
            on_event(dict(event="search", retrieval=dict(healthy, degraded=True, vector_last_error="PRIVATE")))
        if question == "missing":
            on_event(dict(event="search"))
        if question != "no_search":
            on_event(dict(event="search", retrieval=healthy))
        on_event(dict(event="final"))
        return SimpleNamespace(status="passed", answer="", citations=[], rounds=1, tokens=1, elapsed_s=0.1, checks=[])

    monkeypatch.setattr(evaluator, "_build_engine", lambda cfg, mode: SimpleNamespace(run=run))
    monkeypatch.setattr(evaluator, "load_questions", lambda path: items)
    monkeypatch.setattr(run_eval, "_retrieval_probe", lambda cfg: healthy)
    out = tmp_path / "report.json"
    assert compare_modes.main(["--mode", "fake", "--allow-degraded", "--out", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert "PRIVATE" not in str(data)
    for label in compare_modes.MODES:
        result = data[label]
        health = result["summary"]["retrieval_degrade"]
        assert health["degraded_ids"] == ["multi"]
        assert health["n_unknown_items"] == 2
        assert [r["retrieval_health"]["status"] for r in result["rows"]] == [
            "degraded", "unknown", "no_search", "healthy",
        ]
    md = out.with_suffix(".md").read_text(encoding="utf-8")
    assert "未知或未检索" in md and "不可用于论文结论" in md


def test_selftest_warning_only_on_selftest_report():
    """自检产物必须被打上「不可引用」，正常报告则不能出现这条警告。"""
    md = to_markdown(_fake_result(selftest=True), 8, "2026-10-27")
    assert "不可作为实验结论引用" in md and "no_progress" in md  # 说清差异来自假模型
    assert "必然全数降级" not in md
    assert "不可作为实验结论引用" not in to_markdown(_fake_result(selftest=False), 100, "2026-10-27")


@pytest.mark.parametrize("allow", [False, True])
def test_degraded_comparison_keeps_evidence_and_requires_opt_in(tmp_path, monkeypatch, allow):
    from app import eval_worker
    from scripts import compare_modes

    monkeypatch.setattr(eval_worker, "search_health", lambda snapshot: {"retrieval_status": "degraded"})
    out = tmp_path / "nested" / "comparison.json"
    args = ["--mode", "fake", "--limit", "1", "--out", str(out)]
    if allow:
        args.append("--allow-degraded")
    assert compare_modes.main(args) == (0 if allow else 4)
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["loop"]["summary"]["retrieval_degrade"]["verdict"] == "blocked"
    if allow:
        assert "_aborted" not in report
        assert report["pipeline"]["summary"]["retrieval_degrade"]["verdict"] == "blocked"
        assert "不可用于论文结论" in out.with_suffix(".md").read_text(encoding="utf-8")
    else:
        assert report["_aborted"] == "retrieval_degrade_blocked"
        assert "pipeline" not in report
        assert not out.with_suffix(".md").exists()


def test_invalid_mode_rejected_before_model_selection(monkeypatch):
    from app import config
    from scripts import compare_modes

    monkeypatch.setattr(config, "load_config", lambda: pytest.fail("不应加载模型配置"))
    with pytest.raises(SystemExit) as error:
        compare_modes.main(["--mode", "fkae"])
    assert error.value.code == 2


@pytest.mark.parametrize(("mode", "provider", "expected"), [
    ("fake", "openai", "fake"),
    ("normal", "openai", "openai"),
    ("normal", "fake", "fake"),
])
def test_both_modes_use_configured_driver(tmp_path, monkeypatch, mode, provider, expected):
    from app import config
    from app.loop import driver
    from scripts import compare_modes

    providers = []
    cfg = config.Config()
    cfg.llm.provider = provider
    cfg.retrieval.vector_enabled = cfg.retrieval.rerank_enabled = False
    monkeypatch.setattr(config, "load_config", lambda: cfg)

    def build(cfg):
        providers.append(cfg.llm.provider)
        return driver.FakeDriver(mode="normal")

    monkeypatch.setattr(driver, "build_driver", build)
    out = tmp_path / "comparison.json"
    assert compare_modes.main(["--mode", mode, "--limit", "1", "--out", str(out)]) == 0
    assert providers == [expected, expected]
    report = json.loads(out.read_text(encoding="utf-8"))
    assert bool(report.get("_selftest")) == (expected == "fake")
    assert [report[key]["summary"]["mode"] for key in compare_modes.MODES] == ["loop", "pipeline"]


def test_script_runs_offline(tmp_path):
    """端到端：fake 模式跑通，产出 json + md，两种模式都在且 md 自带自检警告。"""
    out = tmp_path / "cmp.json"
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--limit", "3", "--mode", "fake",
         "--out", str(out), "--date", "2026-10-27"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=600, env={**os.environ, "CIVIL_QA_OFFLINE": "1", "CIVIL_QA_OBS": "0"},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data.get("_selftest") is True and "loop" in data and "pipeline" in data
    md = out.with_suffix(".md")
    assert md.exists() and "不可作为实验结论引用" in md.read_text(encoding="utf-8")


# 本模块整体依赖真实语料索引与语料库（`data/index/*` 被 gitignore，可由
# `python -m app.cli ingest` 重建）：契约违规必须红，环境缺前置应 skip。
pytestmark = pytest.mark.usefixtures("index_ready")
