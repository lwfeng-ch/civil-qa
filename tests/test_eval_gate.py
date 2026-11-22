"""评测门禁的契约：未人工确认、题数不一致、子集跑批，都必须被拒绝。

三条性质都对应旧版真实踩过的坑：
1. **未经人工确认的基线必须被拒绝**——自动生成的基线等于「现状」，挡不住回归；
2. **题数不一致必须被拒绝**——按题数容差在换了评测集后毫无意义；
3. **子集不能通过门禁**——`--limit` 跑 3 题就宣称「通过」是最危险的假绿。

`--approve --by` 是显式动作：测试一律用临时文件做基线，绝不写 `data/eval/baseline.json`。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "eval_gate.py"
SMALL_SET = ROOT / "data" / "eval" / "questions.jsonl"  # 12 题，跑得快

sys.path.insert(0, str(ROOT))
from scripts.eval_gate import (  # noqa: E402
    BASELINE_PATHS, GUARDED, GUARDED_QUALITY, _allowed_drop, evaluate_guard,
)


def _run(*args: str):
    """起子进程跑门禁脚本。

    必须显式带 PYTHONIOENCODING / PYTHONUTF8：Windows 上子进程 stdout 走管道时默认按
    本地代码页（cp936）编码，而父进程按 utf-8 解码，于是中文提示全成替换字符，
    `未经人工确认` 这类断言永远匹配不上（实跑过：三条 CLI 用例因此假红，
    ASCII 部分如 approved_by / --approve 却完好）。
    """
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        env={
            **os.environ,
            "CIVIL_QA_OFFLINE": "1",
            "CIVIL_QA_OBS": "0",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        },
    )


def _approved(n=100, completion=0.80, ok=0.70, recall=0.50) -> dict:
    """人工确认过的基线形状，字段与 eval_gate 写出的 payload 一致。"""
    return {"approved_by": "测试确认人", "approved_at": "2026-11-06", "n": n,
            "completion_rate": completion, "overall_ok_rate": ok, "citation_recall": recall}


# -------------------------------------- CLI 契约（贵：每个断言都要起子进程）


def test_baseline_confirmation_contract(tmp_path):
    """缺文件 / 未确认 / 无署名一律拒绝；署名写出的基线才能让同一份结果转绿。"""
    b = tmp_path / "baseline.json"
    args = ("--set", str(SMALL_SET), "--baseline", str(b))
    r = _run(*args)
    assert r.returncode == 1 and "基线文件不存在" in r.stdout and "--approve" in r.stdout
    b.write_text(json.dumps({"n": 12, "completion_rate": 1.0}), encoding="utf-8")
    r = _run(*args)
    assert r.returncode == 1 and "未经人工确认" in r.stdout
    r = _run(*args, "--approve")
    assert r.returncode == 2 and "必须配合 --by" in r.stdout
    r = _run(*args, "--approve", "--by", "测试确认人")
    assert r.returncode == 0, r.stdout + r.stderr
    info = json.loads(b.read_text(encoding="utf-8"))
    assert info["approved_by"] == "测试确认人" and info["n"] == 12 and "approved_at" in info
    r = _run(*args)
    assert r.returncode == 0 and "通过" in r.stdout, r.stdout + r.stderr


def test_mismatched_n_and_regression_are_rejected(tmp_path):
    """换了评测集必须重新确认基线；指标真掉下去必须红，并指明是哪个指标。"""
    b = tmp_path / "baseline.json"
    args = ("--set", str(SMALL_SET), "--baseline", str(b))
    cases = (
        ({**_approved(n=100), "completion_rate": 0.9}, ("题数",)),
        ({**_approved(n=12), "completion_rate": 1.0, "overall_ok_rate": 1.0,
          "citation_recall": 1.0}, ("回归失败", "completion_rate")),
    )
    for payload, markers in cases:
        b.write_text(json.dumps(payload), encoding="utf-8")
        r = _run(*args)
        assert r.returncode == 1, r.stdout + r.stderr
        assert all(m in r.stdout for m in markers), r.stdout


def test_unfilled_or_template_baseline_is_rejected_with_guidance(tmp_path):
    """模板 / 未填写的基线不能当门禁用，且必须告诉人怎么补，而不是只说「没过」。"""
    unfilled = {"approved_by": "", "approved_at": "", "kind": "quality", "n": 100,
                "completion_rate": None, "gold_cover_rate": None}
    tpl = {"_status": "unfilled-template", "kind": "quality", "n": 100, "approved_by": "",
           "_how_to_fill": "python scripts/eval_gate.py --kind quality --approve --by <确认人>",
           "_preconditions": ["先跑真实模型全量"]}
    for name, payload, marker in (("b.json", unfilled, "未经人工确认"), ("tpl.json", tpl, "模板")):
        p = tmp_path / name
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        r = _run("--set", str(SMALL_SET), "--kind", "quality", "--baseline", str(p))
        assert r.returncode == 1, r.stdout + r.stderr
        assert marker in r.stdout and "--approve" in r.stdout, r.stdout


# ------------------------------------------- 纯函数：容差口径必须真的生效


def test_tolerance_caliber_matches_metric_kind():
    """题目比例类按题数容差（至少留 1 条），连续量按绝对点位 0.05，含等号边界。"""
    assert [_allowed_drop(n) for n in (100, 50, 12, 1)] == [2, 1, 1, 1]
    base = _approved()
    # 刚好掉 5 个点要放过，掉 6 个点必须报警（citation_recall 是连续量，不按题数）
    assert evaluate_guard(base, dict(base, citation_recall=0.45), 100) == []
    fails = evaluate_guard(base, dict(base, citation_recall=0.44), 100)
    assert fails and "citation_recall" in fails[0]


@pytest.mark.parametrize(
    "n, overrides, hint",
    [
        (100, {"completion_rate": 0.78}, ""),                 # 掉 2 条：容差边界，放过
        (100, {"completion_rate": 0.77}, "题数容差 2/100"),   # 掉 3 条：必须红
        (50, {"completion_rate": 0.76}, "题数容差 1/50"),     # 同样掉 2 条，50 题集更严
    ],
)
def test_guard_count_tolerance_matches_set_size(n, overrides, hint):
    """容差必须真的参与比较且随题数缩放；报错信息要写出容差是怎么算的。"""
    base = _approved(n=n)
    failures = evaluate_guard(base, dict(base, **overrides), n)
    assert bool(failures) is bool(hint), failures
    if hint:
        assert hint in failures[0], failures[0]


def test_guard_skips_metrics_missing_from_baseline():
    """旧格式基线缺某指标时跳过而不是崩——兼容性优先（两套规则同口径）。"""
    base = {"approved_by": "x", "approved_at": "d", "n": 100, "completion_rate": 0.8}
    cur = {"completion_rate": 0.8}
    assert evaluate_guard(base, cur, 100) == []
    assert evaluate_guard(base, cur, 100, guarded=GUARDED_QUALITY) == []


def test_quality_guard_lower_and_upper_bounds():
    """下限类掉下去要报警；上限类（token / 真罗列比例）超出去也要报警，方向相反。"""
    base = {"approved_by": "x", "approved_at": "2026-11-07", "n": 100, "completion_rate": 0.84,
            "overall_ok_rate": 0.8571, "refusal_accuracy": 1.0, "gold_cover_rate": 0.20,
            "over_cite_excess_rate": 0.22, "avg_tokens": 10524}
    same = {k: base[k] for k in GUARDED_QUALITY}
    assert evaluate_guard(base, same, 100, guarded=GUARDED_QUALITY) == []
    fails = evaluate_guard(base, dict(same, gold_cover_rate=0.10), 100, guarded=GUARDED_QUALITY)
    assert fails and "gold_cover_rate" in fails[0]
    # 恰在容差内（10524 + 1000 = 11524）放过；超上限必须报警并注明是上限类
    assert evaluate_guard(base, dict(same, avg_tokens=11500), 100, guarded=GUARDED_QUALITY) == []
    fails = evaluate_guard(base, dict(same, avg_tokens=12000), 100, guarded=GUARDED_QUALITY)
    assert fails and "avg_tokens" in fails[0] and "上限类" in fails[0]


def test_repo_baseline_layout_and_guarded_metrics():
    """两类基线必须分文件；quality 多守三项；正式基线必须带确认人（防自举基线）。"""
    s, q = BASELINE_PATHS["structural"], BASELINE_PATHS["quality"]
    assert s != q and s.name == "baseline.json" and q.name == "baseline.quality.json"
    extra = set(GUARDED_QUALITY) - set(GUARDED)
    assert {"gold_cover_rate", "over_cite_excess_rate", "avg_tokens"} <= extra
    p = ROOT / "data" / "eval" / "baseline.json"
    if not p.exists():
        pytest.skip("尚未生成正式基线")
    info = json.loads(p.read_text(encoding="utf-8"))
    assert info.get("approved_by"), "基线缺少 approved_by——不允许提交自动生成的基线"
    assert info.get("approved_at") and int(info.get("n", 0)) >= 100


# 本模块整体依赖真实语料索引：干净克隆里 `data/index/*` 被 gitignore，缺索引会让
# Retriever 抛 FileNotFoundError——那不是「契约被破坏」，而是「环境缺前置」。
pytestmark = pytest.mark.usefixtures("index_ready")
