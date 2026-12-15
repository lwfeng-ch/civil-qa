# -*- coding: utf-8 -*-
"""P-1 阶段一守卫：`CIVIL_QA_COVERAGE_GAP` 只留痕、不改判定。

钉住的四件事（缺一条就不算合格）：
1. 关闭态**逐位不变**：checks / status / answer / citations 与改动前完全相同，
   且引擎路径上不产生任何额外字符串；
2. 打开态**只新增** `coverage:gap:*`，status / answer / citations 一字不改
   ——这是本阶段的全部意义（先量误报率，再谈门控）；
3. 判据不用 gold、不用题集：只看「回填顺序前 N」与「citations」两个入参；
4. env 覆盖非法时退回默认，不做静默放宽（防止「设成 0 就全部放过」）。
"""
from __future__ import annotations

import pytest

from app.loop import coverage_gap


# ---------------------------------------------------------------- 开关语义


def test_switch_off_by_default():
    assert coverage_gap.switch_on({}) is False
    assert coverage_gap.switch_on({"CIVIL_QA_COVERAGE_GAP": ""}) is False
    assert coverage_gap.switch_on({"CIVIL_QA_COVERAGE_GAP": "0"}) is False
    assert coverage_gap.switch_on({"CIVIL_QA_COVERAGE_GAP": "off"}) is False


@pytest.mark.parametrize("v", ["1", "true", "TRUE", "yes", "on", " On "])
def test_switch_on_truthy(v):
    assert coverage_gap.switch_on({"CIVIL_QA_COVERAGE_GAP": v}) is True


def test_horizon_default_is_six():
    assert coverage_gap.RANK_HORIZON == 6
    assert coverage_gap.rank_horizon_from_env({}) == 6


@pytest.mark.parametrize("raw", ["0", "-3", "abc", "  "])
def test_horizon_invalid_falls_back(raw):
    """非法口径不得静默放宽（尤其 0 不能被理解成「不限」）。"""
    assert coverage_gap.rank_horizon_from_env({"CIVIL_QA_COVERAGE_GAP_HORIZON": raw}) == 6


def test_horizon_env_override_valid():
    assert coverage_gap.rank_horizon_from_env({"CIVIL_QA_COVERAGE_GAP_HORIZON": "3"}) == 3


# ---------------------------------------------------------------- 纯函数语义


def test_find_gaps_basic():
    ranked = ["A#1", "A#2", "A#3", "A#4", "A#5", "A#6", "A#7"]
    cites = ["A#2"]
    assert coverage_gap.find_gaps(ranked, cites) == ["A#1", "A#3", "A#4", "A#5", "A#6"]


def test_find_gaps_respects_horizon():
    """超出 horizon 的条文不算「该引未引」（已被引用预算挤掉）。"""
    ranked = ["A#1", "A#2", "A#3"]
    assert coverage_gap.find_gaps(ranked, [], horizon=2) == ["A#1", "A#2"]
    assert coverage_gap.find_gaps(ranked, [], horizon=3) == ["A#1", "A#2", "A#3"]


def test_find_gaps_all_cited_is_empty():
    ranked = ["A#1", "A#2"]
    assert coverage_gap.find_gaps(ranked, ["A#1", "A#2"]) == []


def test_find_gaps_empty_pool_is_empty():
    assert coverage_gap.find_gaps([], ["A#1"]) == []


def test_find_gaps_preserves_pool_order():
    ranked = ["A#9", "A#3", "A#7"]
    assert coverage_gap.find_gaps(ranked, []) == ["A#9", "A#3", "A#7"]


def test_find_gaps_dedups():
    ranked = ["A#1", "A#1", "A#2"]
    assert coverage_gap.find_gaps(ranked, []) == ["A#1", "A#2"]


# ---------------------------------------------------------------- 关闭态零行为


def test_gap_checks_empty_when_off():
    ranked = ["A#1", "A#2", "A#3"]
    assert coverage_gap.gap_checks(ranked, [], env={}) == []


def test_gap_detail_empty_when_off():
    assert coverage_gap.gap_detail(["A#1"], [], env={}) == {}


def test_gap_checks_when_on():
    ranked = ["A#1", "A#2", "A#3"]
    out = coverage_gap.gap_checks(ranked, ["A#2"], env={"CIVIL_QA_COVERAGE_GAP": "1"})
    assert out == ["coverage:gap:A#1", "coverage:gap:A#3"]


def test_gap_detail_when_on_has_ranks():
    ranked = ["A#1", "A#2", "A#3"]
    d = coverage_gap.gap_detail(ranked, ["A#2"], env={"CIVIL_QA_COVERAGE_GAP": "1"})
    assert d["horizon"] == 6
    assert d["n_ranked"] == 3
    assert d["n_cited"] == 1
    assert d["gaps"] == [{"id": "A#1", "rank": 1}, {"id": "A#3", "rank": 3}]


# ---------------------------------------------------------------- 引擎路径：只留痕


class _FakeEngine:
    """`_enrich` 只依赖 `_last_ranked_ids` / retriever / cfg，用桩钉住。"""

    def __init__(self, ranked):
        self._last_ranked_ids = list(ranked)


def _res_with(cites):
    from app.loop.engine import RunResult
    from app.verify.verdict import Citation

    return RunResult(
        status="passed",
        answer="答案正文",
        citations=[
            Citation(article_id=c, law="民法典", article_no=int(c.split("#")[-1].strip("第条")), article_no_cn="", snippet="")
            for c in cites
        ],
        checks=["refs:2"],
        evidence_ids=list(cites),
    )


def test_checks_only_never_changes_status(monkeypatch):
    """打开留痕后，status / answer / citations 必须一字不改。"""
    from app.loop.engine import Engine

    monkeypatch.setenv("CIVIL_QA_COVERAGE_GAP", "1")
    eng = _FakeEngine(["《民法典》#第1条", "《民法典》#第2条", "《民法典》#第3条"])
    res = _res_with(["《民法典》#第2条"])
    before = (res.status, res.answer, [c.article_id for c in res.citations])

    Engine._enrich(eng, res, "问题")

    after = (res.status, res.answer, [c.article_id for c in res.citations])
    assert before == after, "留痕阶段不得改动 status / answer / citations"
    assert any(c.startswith("coverage:gap:") for c in res.checks)
    assert "coverage:gap:《民法典》#第1条" in res.checks


def test_off_is_bitwise_noop(monkeypatch):
    """关闭时 checks 必须与改动前逐位相同（只有原有的 refs:2）。"""
    from app.loop.engine import Engine

    monkeypatch.delenv("CIVIL_QA_COVERAGE_GAP", raising=False)
    eng = _FakeEngine(["《民法典》#第1条", "《民法典》#第2条"])
    res = _res_with(["《民法典》#第2条"])
    Engine._enrich(eng, res, "问题")
    assert res.checks == ["refs:2"]


def test_diag_exception_never_breaks_main_path(monkeypatch):
    """诊断抛错不得让主链路崩：必须降级为一条 error 诊断项。"""
    from app.loop.engine import Engine

    class _Boom(list):
        def __bool__(self):
            raise RuntimeError("boom")

    monkeypatch.setenv("CIVIL_QA_COVERAGE_GAP", "1")
    eng = _FakeEngine(["《民法典》#第1条"])
    eng._last_ranked_ids = _Boom(["《民法典》#第1条"])  # 故意制造异常
    res = _res_with(["《民法典》#第2条"])

    Engine._enrich(eng, res, "问题")
    assert res.status == "passed"
    assert any(c.startswith("coverage:gap:error:") for c in res.checks)
