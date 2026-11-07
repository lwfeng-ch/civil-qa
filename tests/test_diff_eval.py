"""逐题对比工具的契约：冒烟验证必须能回答「修好了没 / 伤到正常题没 / 成本降了没」。

为什么需要这层测试
------------------
总分是个会掩盖方向的数字：修好 3 题、改坏 3 题，完成率不变，
但「谁被修好、谁被改坏」决定下一步该往哪走。这个工具的输出直接用于
「能不能进全量」的判断，所以判据必须钉死：

  - 改坏 > 0 → 不许进全量（修复伤到正常路径）
  - 修好 > 0 且改坏 = 0 → 可以进全量
  - 没修好但成本降（如答案指纹 doom 检测止血）→ 也算有效修复

成本行的方向也要钉死：token 上升时必须写「增加」，
不能出现「省 -50,231」这种自相矛盾的话（第一版就踩过）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.diff_eval import compare, render  # noqa: E402


def _write(path: Path, rows: list[dict]) -> Path:
    path.write_text(json.dumps({"rows": rows}, ensure_ascii=False), encoding="utf-8")
    return path


def _row(i: str, status: str, rounds: int = 2, tokens: int = 5000, cits: int = 2) -> dict:
    return {"id": i, "category": "single", "status": status, "rounds": rounds,
            "tokens": tokens, "citations": [f"c{k}" for k in range(cits)], "checks": []}


def test_detects_fixed_and_broken(tmp_path):
    """修好与改坏必须分开统计——总分相同但方向相反。"""
    old = _write(tmp_path / "old.json", [
        _row("A", "give_up", 9, 40000, 0),
        _row("B", "passed", 2, 5000, 2),
        _row("C", "passed", 2, 5000, 2),
    ])
    new = _write(tmp_path / "new.json", [
        _row("A", "passed", 3, 9000, 3),      # 修好
        _row("B", "give_up", 5, 20000, 0),    # 改坏
        _row("C", "passed", 2, 5000, 2),      # 不变
    ])
    res = compare(str(old), str(new))
    assert res["n_fixed"] == 1 and res["fixed_ids"] == ["A"]
    assert res["n_broken"] == 1 and res["broken_ids"] == ["B"]
    assert res["n_compared"] == 3


def test_broken_blocks_full_run(tmp_path):
    """有改坏就必须明确说「不宜进全量」——这是工具最重要的判据。"""
    old = _write(tmp_path / "o.json", [_row("B", "passed")])
    new = _write(tmp_path / "n.json", [_row("B", "degraded")])
    text = render(compare(str(old), str(new)))
    assert "不宜进全量" in text
    assert "改坏" in text


def test_cost_reduction_counts_as_valid_when_not_fixed(tmp_path):
    """没修好但成本降了，也算有效修复（止血类改动的判据）。"""
    old = _write(tmp_path / "o.json", [_row("A", "give_up", 9, 40000, 0)])
    new = _write(tmp_path / "n.json", [_row("A", "give_up", 3, 12000, 0)])
    res = compare(str(old), str(new))
    assert res["n_fixed"] == 0
    assert res["tokens_saved"] == 28000
    text = render(res)
    assert "止血" in text


def test_cost_increase_wording_is_correct(tmp_path):
    """token 上升时必须写「增加」，不能出现「省 -N」（第一版的自相矛盾 bug）。"""
    old = _write(tmp_path / "o.json", [_row("A", "passed", 2, 5000)])
    new = _write(tmp_path / "n.json", [_row("A", "passed", 3, 9000)])
    text = render(compare(str(old), str(new)))
    assert "增加" in text
    assert "省 -" not in text


def test_no_effective_change_is_flagged(tmp_path):
    """既没修好也没降成本 → 提示先查「改动是否真的加载了」。"""
    old = _write(tmp_path / "o.json", [_row("A", "give_up", 5, 20000, 0)])
    new = _write(tmp_path / "n.json", [_row("A", "give_up", 5, 20000, 0)])
    text = render(compare(str(old), str(new)))
    assert "mtime" in text


def test_only_failed_of_filters_scope(tmp_path):
    """`--only-failed-of old` 只看旧结果里失败的题——冒烟验证的正确用法。"""
    old = _write(tmp_path / "o.json", [_row("FAIL", "give_up", 9, 40000, 0), _row("OK", "passed")])
    new = _write(tmp_path / "n.json", [_row("FAIL", "passed", 3, 9000, 3), _row("OK", "passed")])
    res = compare(str(old), str(new), only_failed_of="old")
    assert res["n_compared"] == 1
    assert res["fixed_ids"] == ["FAIL"]


def test_missing_common_ids(tmp_path):
    """两份结果无共同题号时返回 0，由 main 报错，不崩。"""
    old = _write(tmp_path / "o.json", [_row("A", "passed")])
    new = _write(tmp_path / "n.json", [_row("Z", "passed")])
    assert compare(str(old), str(new))["n_compared"] == 0


# ------------------------------------ 不稳定题标注（跨多份跑批的状态序列）


def test_history_marks_unstable_items(tmp_path):
    """同一题在多次跑批里出现 ≥2 种 status → 标 `unstable`。

    为什么必须有这个：实测 T08/T49/T63 在三次跑批里跑出三种状态，
    把「这一次 failed → 那一次 passed」当成「修好了」会得出错误归因
    （我本人踩过：误判「v5 改坏 4 题」，其中 3 道在全量里其实 passed）。
    """
    h1 = _write(tmp_path / "h1.json", [_row("A", "passed"), _row("B", "passed")])
    h2 = _write(tmp_path / "h2.json", [_row("A", "degraded"), _row("B", "passed")])
    old = _write(tmp_path / "o.json", [_row("A", "degraded"), _row("B", "passed")])
    new = _write(tmp_path / "n.json", [_row("A", "passed"), _row("B", "passed")])

    res = compare(str(old), str(new), history=[str(h1), str(h2)])
    # A 出现 passed/degraded/passed → 不稳定；B 全程 passed → 稳定
    assert res["unstable_ids"] == ["A"]
    assert res["n_unstable"] == 1
    byid = {x["id"]: x for x in res["items"]}
    assert byid["A"]["unstable"] is True
    assert byid["A"]["status_history"] == ["passed", "degraded"]
    assert byid["B"]["unstable"] is False


def test_render_warns_unstable_not_for_attribution(tmp_path):
    """报告开头必须写明「不稳定题不得用于版本间归因」——这是工具的护栏作用。

    构造：A 在两份历史里分别是 passed / degraded（≥2 种状态）→ unstable。
    """
    h1 = _write(tmp_path / "h1.json", [_row("A", "passed")])
    h2 = _write(tmp_path / "h2.json", [_row("A", "degraded")])
    old = _write(tmp_path / "o.json", [_row("A", "degraded")])
    new = _write(tmp_path / "n.json", [_row("A", "passed")])
    text = render(compare(str(old), str(new), history=[str(h1), str(h2)]))
    assert "不得用于版本间归因" in text
    assert "unstable" in text


def test_single_history_file_cannot_judge_stability(tmp_path):
    """只有一份历史时无法判断稳定性（只有一种状态），不应标 unstable。"""
    h = _write(tmp_path / "h.json", [_row("A", "passed")])
    old = _write(tmp_path / "o.json", [_row("A", "degraded")])
    new = _write(tmp_path / "n.json", [_row("A", "passed")])
    res = compare(str(old), str(new), history=[str(h)])
    assert res["n_unstable"] == 0
    assert res["n_fixed"] == 1   # 变化本身仍被正确识别为「修好」


def test_history_missing_file_is_ignored(tmp_path):
    """历史文件读不到时不能崩，只是少一份参照。"""
    old = _write(tmp_path / "o.json", [_row("A", "passed")])
    new = _write(tmp_path / "n.json", [_row("A", "passed")])
    res = compare(str(old), str(new), history=[str(tmp_path / "nope.json")])
    assert res["n_compared"] == 1
    assert res["n_unstable"] == 0


def test_no_history_means_no_unstable_marks(tmp_path):
    """不给 --history 时不该凭空标不稳定（只有两份数据，无从判断）。"""
    old = _write(tmp_path / "o.json", [_row("A", "degraded")])
    new = _write(tmp_path / "n.json", [_row("A", "passed")])
    res = compare(str(old), str(new))
    assert res["n_unstable"] == 0
