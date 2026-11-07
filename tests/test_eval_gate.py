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

sys.path.insert(0, str(ROOT))
from scripts.eval_gate import _allowed_drop, evaluate_guard  # noqa: E402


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


# ------------------------------------------------------------------
# 容差口径的单测：不起 Retriever，纯函数级验证「按题数算」真的生效。
# 背景：`_allowed_drop()` 曾只出现在提示语里、从未参与比较，
# 于是「100 题允许掉 2 条」的承诺实际是「掉 1 条就红」。不报错，只是门禁过严/无声失效。
# ------------------------------------------------------------------



def _approved_baseline(n: int = 100, completion: float = 0.80, ok: float = 0.70, recall: float = 0.50):
    return {
        "approved_by": "测试确认人",
        "approved_at": "2026-11-06",
        "n": n,
        "completion_rate": completion,
        "overall_ok_rate": ok,
        "citation_recall": recall,
    }


def test_allowed_drop_is_two_for_100_and_one_for_small_sets():
    assert _allowed_drop(100) == 2
    assert _allowed_drop(50) == 1
    assert _allowed_drop(12) == 1
    # 极小集合也必须至少留 1 条，否则浮点波动就红
    assert _allowed_drop(1) == 1


def test_guard_tolerates_two_dropped_items_on_100():
    """100 题掉 2 条（0.02）必须放过——这正是 --kind quality 的承诺口径。"""
    base = _approved_baseline()
    cur = dict(base, completion_rate=0.78, overall_ok_rate=0.68, citation_recall=0.50)
    assert evaluate_guard(base, cur, 100) == []


def test_guard_tolerates_one_dropped_item_on_100():
    base = _approved_baseline()
    cur = dict(base, completion_rate=0.79, overall_ok_rate=0.69, citation_recall=0.50)
    assert evaluate_guard(base, cur, 100) == []


def test_guard_catches_three_dropped_items_on_100():
    """掉 3 条（0.03）必须报警：容差不是无限放宽。"""
    base = _approved_baseline()
    cur = dict(base, completion_rate=0.77, overall_ok_rate=0.68, citation_recall=0.50)
    failures = evaluate_guard(base, cur, 100)
    assert failures
    assert "completion_rate" in "；".join(failures)
    # 信息里要写清容差是怎么算的，否则无法解释为什么 0.77 不合格
    assert "题数容差 2/100" in failures[0]


def test_guard_catches_recall_dip_beyond_five_points():
    """citation_recall 是连续量，按绝对点位 0.05 算，不按题数。"""
    base = _approved_baseline()
    cur = dict(base, completion_rate=0.80, overall_ok_rate=0.70, citation_recall=0.44)
    failures = evaluate_guard(base, cur, 100)
    assert failures and "citation_recall" in failures[0]
    # 刚好掉 5 个点要放过（边界含等号）
    cur2 = dict(base, completion_rate=0.80, overall_ok_rate=0.70, citation_recall=0.45)
    assert evaluate_guard(base, cur2, 100) == []


def test_guard_skips_metrics_missing_from_baseline():
    """旧格式基线缺某指标时跳过，不能直接崩——兼容性优先。"""
    base = {"approved_by": "x", "approved_at": "d", "n": 100, "completion_rate": 0.8}
    cur = {"completion_rate": 0.8}
    assert evaluate_guard(base, cur, 100) == []


def test_industrial_tolerance_scales_with_set_size():
    """容差随题数缩放：同样「掉 2 条」，在 50 题集上就是 0.04 而不是 0.02。"""
    base = _approved_baseline(n=50, completion=0.80, ok=0.70, recall=0.50)
    # 50 题只允许掉 1 条 = 0.02，掉 2 条应报警
    cur = dict(base, completion_rate=0.76, overall_ok_rate=0.70, citation_recall=0.50)
    assert evaluate_guard(base, cur, 50)


def test_unfilled_baseline_is_rejected_with_guidance(tmp_path):
    """未填写的基线（approved_by 为空 / 数字全 null）必须被拒，并给出补全步骤。

    这条防的是「把模板当基线」：模板里数字全为 null，若被当成基线，
    门禁要么空转（全 None 跳过比较）、要么报一堆莫名其妙的回归。
    （历史：曾用 `baseline.quality.template.json` 承载模板，正式基线落地后模板已删除；
    这里直接构造未填写的基线，不再依赖那个文件是否存在。）
    """
    p = tmp_path / "b.json"
    p.write_text(json.dumps({
        "approved_by": "",
        "approved_at": "",
        "kind": "quality",
        "n": 100,
        "completion_rate": None,
        "gold_cover_rate": None,
    }, ensure_ascii=False), encoding="utf-8")
    r = _run("--set", str(SMALL_SET), "--baseline", str(p), "--kind", "quality")
    assert r.returncode == 1
    assert "未经人工确认" in r.stdout
    # 必须告诉人怎么确认，而不是只说「没过」
    assert "--approve" in r.stdout


def test_template_marker_still_rejected_if_reintroduced(tmp_path):
    """若将来又引入 `_status: unfilled-template` 标记的模板，必须被显式拒绝。"""
    p = tmp_path / "tpl.json"
    p.write_text(json.dumps({
        "_status": "unfilled-template",
        "_how_to_fill": "python scripts/eval_gate.py --kind quality --approve --by <确认人>",
        "_preconditions": ["先跑真实模型全量"],
        "kind": "quality", "n": 100, "approved_by": "",
    }, ensure_ascii=False), encoding="utf-8")
    r = _run("--set", str(SMALL_SET), "--baseline", str(p), "--kind", "quality")
    assert r.returncode == 1
    assert "模板" in r.stdout


# ------------------------------------------ 双基线文件 + quality 门禁


def test_baseline_paths_are_separate_files():
    """structural 与 quality 必须落在**两个不同文件**。

    早期是单文件 + `kind` 字段，`--approve` 直接 write_text 覆盖：
    确认质量基线会把结构基线冲掉，两类基线历史无法比对。
    """
    from scripts.eval_gate import BASELINE_PATHS

    s, q = BASELINE_PATHS["structural"], BASELINE_PATHS["quality"]
    assert s != q
    assert s.name == "baseline.json"
    assert q.name == "baseline.quality.json"


def test_quality_guard_covers_more_metrics_than_structural():
    """quality 基线要多守 gold_cover / over_cite_excess / avg_tokens 三项。"""
    from scripts.eval_gate import GUARDED, GUARDED_QUALITY

    extra = set(GUARDED_QUALITY) - set(GUARDED)
    assert {"gold_cover_rate", "over_cite_excess_rate", "avg_tokens"} <= extra


def test_quality_guard_catches_regression():
    """quality 基线的回退必须被抓到，且指明是哪个指标。"""
    from scripts.eval_gate import GUARDED_QUALITY, evaluate_guard

    base = {
        "approved_by": "x", "approved_at": "2026-11-07", "n": 100,
        "completion_rate": 0.84, "overall_ok_rate": 0.8571, "refusal_accuracy": 1.0,
        "gold_cover_rate": 0.20, "over_cite_excess_rate": 0.22, "avg_tokens": 10524,
    }
    same = {k: base[k] for k in GUARDED_QUALITY}
    assert evaluate_guard(base, same, 100, guarded=GUARDED_QUALITY) == []

    bad = dict(same, gold_cover_rate=0.10)
    fails = evaluate_guard(base, bad, 100, guarded=GUARDED_QUALITY)
    assert fails and "gold_cover_rate" in fails[0]


def test_quality_guard_upper_bound_metrics():
    """`avg_tokens` / `over_cite_excess_rate` 是**上限类**：超过就要报警。

    方向与下限类相反——v5 比 v3 贵 66%，必须有人盯着不许再涨。
    """
    from scripts.eval_gate import GUARDED_QUALITY, evaluate_guard

    base = {
        "approved_by": "x", "approved_at": "2026-11-07", "n": 100,
        "completion_rate": 0.84, "overall_ok_rate": 0.8571, "refusal_accuracy": 1.0,
        "gold_cover_rate": 0.20, "over_cite_excess_rate": 0.22, "avg_tokens": 10524,
    }
    # 恰好在容差内（10524 + 1000 = 11524）
    ok = dict({k: base[k] for k in GUARDED_QUALITY}, avg_tokens=11500)
    assert evaluate_guard(base, ok, 100, guarded=GUARDED_QUALITY) == []
    # 超上限
    over = dict({k: base[k] for k in GUARDED_QUALITY}, avg_tokens=12000)
    fails = evaluate_guard(base, over, 100, guarded=GUARDED_QUALITY)
    assert fails and "avg_tokens" in fails[0] and "上限类" in fails[0]


def test_quality_guard_skips_metrics_missing_from_baseline():
    """baseline 缺某指标时跳过，不崩——兼容早期不含 gold_cover 的基线文件。"""
    from scripts.eval_gate import GUARDED_QUALITY, evaluate_guard

    base = {"approved_by": "x", "approved_at": "d", "n": 100, "completion_rate": 0.84}
    cur = {"completion_rate": 0.84}
    assert evaluate_guard(base, cur, 100, guarded=GUARDED_QUALITY) == []

# 本模块整体依赖真实语料索引：干净克隆里 `data/index/*` 被 gitignore，
# 缺索引会让 Retriever 抛 FileNotFoundError，那不是「契约被破坏」而是「环境缺前置」。
# 故整模块声明 index_ready：无索引时 skip，有索引时照常全跑。
# 注意：这条不能用于掩盖契约违规——契约违规必须红。
pytestmark = pytest.mark.usefixtures("index_ready")
