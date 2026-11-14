# -*- coding: utf-8 -*-
"""引用选择判据的契约测试。

三条是这个文件的立身之本：

1. **四道门真的在起作用**：把门放开，人工判为「可辩护」的候选就会被误标 ——
   故本文件里严格 / 放宽两组断言互为反例，删掉任何一道门，测试必然变红。
   这是任务卡要求的「反事实自检」，不是恒真或恒空。
2. **开关默认关闭**：`CIVIL_QA_CITATION_SELECT` 未设真值时线上代理判据恒返回空列表；
   `app/loop/engine.py` 未接线，因此关掉开关后行为逐位等于改动前。
3. **口径不另立**：覆盖率一律走 `app/judge.py::text_overlap`，与要点判定同一度量。

全部离线（`tests/conftest.py` 已注入 `CIVIL_QA_OFFLINE=1`），不触网。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.loop import citation as cs

ROOT = Path(__file__).resolve().parent.parent

# 6 个字 → 5 个二元组：甲乙 乙丙 丙丁 丁戊 戊己
DIM = "甲乙丙丁戊己"


def test_switch_defaults_off():
    """默认关闭：未设环境变量时开关为假，线上判据不产生任何建议。"""
    assert cs.switch_on({}) is False
    assert cs.switch_on({cs.SWITCH_ENV: "0"}) is False
    assert cs.switch_on({cs.SWITCH_ENV: "off"}) is False
    assert cs.switch_on({cs.SWITCH_ENV: "on"}) is True
    assert cs.switch_on({cs.SWITCH_ENV: "TRUE"}) is True


def test_runtime_hints_empty_when_switch_off(monkeypatch):
    monkeypatch.delenv(cs.SWITCH_ENV, raising=False)
    hints = cs.runtime_gap_hints("条文问题", "答案", [("a", "条文正文")])
    assert hints == []


def test_runtime_hints_fire_when_explicitly_enabled(monkeypatch):
    """只有显式打开才产出建议；并且每题默认最多 1 条（避免把答案喂成罗列）。"""
    monkeypatch.setenv(cs.SWITCH_ENV, "1")
    hints = cs.runtime_gap_hints("条文问题", "答案", [("a", "条文正文")])
    assert hints == ["a"]
    two = cs.runtime_gap_hints("条文问题", "答案", [("a", "条文正文"), ("b", "条文条文二")])
    assert two == ["a"], "默认每题最多补 1 条，否则会把答案改成罗列"


def test_g1_dimension_gate_excludes_unrelated_candidate():
    gaps = cs.missing_gaps([DIM], answer="完全无关的结论", candidates=[("x", "不相干的条文内容")])
    assert gaps == []


def test_gap_detected_when_dimension_present_and_answer_misses_it():
    gaps = cs.missing_gaps([DIM], answer="结论丁戊", candidates=[("x", "甲乙丙丁")])
    assert len(gaps) == 1
    assert gaps[0].candidate_id == "x"
    assert gaps[0].dim == DIM
    assert gaps[0].dim_sim == pytest.approx(0.6)
    assert gaps[0].dim_cov == pytest.approx(0.2)


def test_g2_answer_coverage_gate_excludes_covered_dimension():
    gaps = cs.missing_gaps([DIM], answer="甲乙丙丁戊己都要讲清", candidates=[("x", "甲乙丙丁")])
    assert gaps == []


def test_g3_dominance_gate_excludes_better_cited_article():
    """已引条文对该维度更贴合时，缺的那条属合法精炼（人工抽读里 T56 即此形态）。"""
    cfg = cs.GateConfig(dim_min=0.30, margin=0.00, sub_max=2.0, kp_threshold=0.40)
    gaps = cs.missing_gaps(
        [DIM],
        answer="无",
        candidates=[("x", "甲乙丙")],
        cited_texts=["甲乙丙丁戊己条文"],
        cfg=cfg,
    )
    assert gaps == []


def test_g4_same_institution_gate_excludes_near_duplicate():
    """同制度内已有条文正文高度重合时不上报（人工抽读里 T03 即此形态）。"""
    cfg = cs.GateConfig(dim_min=0.30, margin=-9.0, sub_max=0.40, kp_threshold=0.40)
    gaps = cs.missing_gaps(
        [DIM],
        answer="无",
        candidates=[("x", "甲乙丙丁")],
        cited_texts=["甲乙丙丁戊己的规定"],
        cfg=cfg,
    )
    assert gaps == []


def test_cited_candidate_is_never_flagged():
    gaps = cs.missing_gaps(
        [DIM],
        answer="无",
        candidates=[("x", "甲乙丙丁")],
        cited_ids=["x"],
        cited_texts=[],
    )
    assert gaps == []


def test_counterfactual_all_gates_off_must_flag_the_defensible_case():
    """反事实自检：把四道门全部放开，人工判为「可辩护」的候选必然被误标。

    这一对断言方向相反 —— 删掉 `missing_gaps` 里的任何一道门，
    要么严格侧变红（误标出现），要么放宽侧变红（门控失灵），不存在恒真/恒空。
    """
    cand = [("《民法典》#第369条", "甲乙丙丁")]
    cited = ["甲乙丙丁戊己的规定"]

    strict = cs.missing_gaps([DIM], answer="无", candidates=cand, cited_texts=cited)
    assert strict == [], "定档判据下可辩护的候选不得被误标（FP 必须为 0）"

    loose = cs.GateConfig(dim_min=0.0, margin=-9.0, sub_max=9.0, kp_threshold=2.0)
    flagged = cs.missing_gaps([DIM], answer="无", candidates=cand, cited_texts=cited, cfg=loose)
    assert flagged, "门控若被移除，这条必然被误标——这正是判据真的在生效的证据"


def test_pre_registered_config_matches_report():
    """定档值与报告 §3 写死的参数一致，防止代码与报告悄悄分叉。"""
    cfg = cs.PRE_REGISTERED
    assert (cfg.dim_min, cfg.margin, cfg.sub_max, cfg.kp_threshold) == (0.30, 0.00, 0.40, 0.40)


def test_missing_gaps_is_deterministic():
    args = ([DIM], "无", [("x", "甲乙丙丁"), ("y", "不相干")])
    first = [g.as_dict() for g in cs.missing_gaps(*args)]
    second = [g.as_dict() for g in cs.missing_gaps(*args)]
    assert first == second


def _real_data():
    """读取离线复核所需的本地产物；任一缺失即返回 None（环境缺前置，不是契约违规）。"""
    art_p = ROOT / "data" / "index" / "articles.jsonl"
    item_p = ROOT / "data" / "eval" / "case_testset_v1.jsonl"
    ev_p = ROOT / "reports" / "eval-v5-full-2026-11-07.json"
    if not (art_p.exists() and item_p.exists() and ev_p.exists()):
        return None
    arts: dict[str, str] = {}
    for line in art_p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        a = json.loads(line)
        arts[str(a.get("id"))] = a.get("text") or ""
    items: dict[str, dict] = {}
    for line in item_p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        it = json.loads(line)
        items[str(it.get("id"))] = it
    rows = {str(r.get("id")): r for r in json.loads(ev_p.read_text(encoding="utf-8"))["rows"]}
    return arts, items, rows


# 人工抽读标签（reports/audit-gold-omission-5cases-2026-11-07.md 第五节）。
# 表：True = 真遗漏，False = 合法精炼。
MANUAL = {
    ("T28", "《民法典》#第499条"): True,
    ("T73", "《民法典》#第1152条"): True,
    ("T03", "《民法典》#第369条"): False,
    ("T56", "《民法典》#第963条"): False,
    ("T71", "《民法典》#第1019条"): False,
}


def test_pre_registered_gates_reproduce_manual_labels():
    """定档判据必须复现人工判别方向：两例真遗漏判出、三例可辩护不判出。"""
    data = _real_data()
    if data is None:
        pytest.skip("缺少索引或评测产物，属环境缺前置")
    arts, items, rows = data

    # 四格计数。**不能用「处理条数」冒充「误标条数」**：
    # 第一版本把 `fp += 1` 无条件写在 `assert not gaps` 之后，于是 fp 恒等于
    # 「可辩护案例的个数」（3），与真实误标数无关 —— 判据完全正确时也会红，
    # 而且失败信息会指向「FP=3」，看上去像判据把三例全误标了，实际一条没误标。
    # 与本项目 §10.2「指标不报错、只是变成别的数」同型，故这里显式分开四格。
    tp = fn = fp = tn = 0
    flagged_ids: list[str] = []
    for (qid, gid), truth in MANUAL.items():
        row = rows.get(qid)
        item = items.get(qid)
        if row is None or item is None or not arts.get(gid):
            pytest.skip(f"{qid} 缺少必要数据，属环境缺前置")
        cited = [c for c in (row.get("citations") or []) if c != gid]
        gaps = cs.missing_gaps(
            [str(p) for p in (item.get("key_points") or [])],
            row.get("answer") or "",
            [(gid, arts[gid])],
            cited_ids=cited,
            cited_texts=[arts[c] for c in cited if c in arts],
        )
        flagged = bool(gaps)
        if flagged:
            flagged_ids.append(f"{qid}#{gid.split('#')[-1]}")
        if truth and flagged:
            tp += 1
        elif truth:
            fn += 1
        elif flagged:
            fp += 1
        else:
            tn += 1

    assert fp == 0, f"可辩护案例被误标（FP 必须为 0），误标={[i for i in flagged_ids]}"
    assert tp == 2, f"两例真遗漏必须判出（T28#第499条、T73#第1152条），实际 TP={tp} 判出={flagged_ids}"
    assert (fn, tn) == (0, 3), f"四格应为 TP/FN/FP/TN = 2/0/0/3，实际 {tp}/{fn}/{fp}/{tn}"
