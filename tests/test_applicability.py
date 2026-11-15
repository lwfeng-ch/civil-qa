"""适用性校验（P0-2）的回归守卫（2026-11-15）。

设计约束在这里逐条变成断言，而不是只写在注释里：

- 年龄→行为能力的分界必须能在 ``data/index/`` 找到出处（第17/18/19/20条原文）：
  语料一改就红，这是「不得虚构法条内容」在测试层的落实；
- 「不适用」只允许由硬冲突得出（行为能力档位相斥，或命中**人工核验**的排除项），
  其余一律 unknown / 信息不足，绝不强行判定；
- 适用性只重排、不删除候选：``apply_rerank`` 的返回集合与输入恒等；
- 语料没有结构化适用条件，故只产出「待人工核验清单」，未核验标注不得参与判定。

**反事实守卫**：删掉 ``apply_rerank`` 首支 ``if not on: return list(candidates)`` 后，
``test_rerank_off_is_identity`` 必然变红（关闭态不再逐位等于输入）；删掉重排逻辑后
``test_rerank_on_reorders_and_never_drops`` 必然变红。两条各自守一个方向。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.applicability import (
    RESULT_FIELDS,
    AnnotationRecord,
    ApplicabilityLevel,
    apply_rerank,
    audit,
    evaluate,
    extract_facts,
    load_annotations,
    rank_signal,
    switch_on,
)
from app.applicability.conditions import (
    capacity_terms_in,
    conditions_of_text,
    element_terms_in,
    is_reference_article,
)
from app.applicability.facts import (
    ADULT_AGE,
    LIMITED_AGE,
    VIEWED_AS_ADULT_FROM,
    capacity_of_age,
    read_age,
)

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "data" / "index" / "articles.jsonl"

_ROWS: list[dict] | None = None


def _rows() -> list[dict]:
    """读语料（只读，不写）。语料缺失时跳过接地断言，而不是伪造条文。"""
    global _ROWS
    if _ROWS is None:
        if not CORPUS.exists():
            pytest.skip("语料缺失，跳过接地断言")
        out: list[dict] = []
        for line in CORPUS.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        _ROWS = out
    return _ROWS


def _civil(no: int) -> dict:
    for r in _rows():
        if r.get("law_abbr") == "民法典" and r.get("article_no") == no:
            return r
    pytest.skip(f"语料中缺《民法典》第{no}条")


# ---------------- 1. 分档常数必须在语料里有出处 ----------------


def test_age_thresholds_are_grounded_in_corpus():
    assert (ADULT_AGE, LIMITED_AGE, VIEWED_AS_ADULT_FROM) == (18, 8, 16)
    a17 = _civil(17)["text"]
    a18 = _civil(18)["text"]
    a19 = _civil(19)["text"]
    a20 = _civil(20)["text"]
    assert "十八周岁" in a17 and "成年人" in a17
    assert "十六周岁" in a18 and "视为完全民事行为能力人" in a18
    assert "八周岁" in a19 and "限制民事行为能力人" in a19
    assert "不满八周岁" in a20 and "无民事行为能力人" in a20


def test_capacity_bands():
    assert capacity_of_age(0) == "无民事行为能力人"
    assert capacity_of_age(5) == "无民事行为能力人"
    assert capacity_of_age(7) == "无民事行为能力人"
    assert capacity_of_age(8) == "限制民事行为能力人"
    assert capacity_of_age(17) == "限制民事行为能力人"
    assert capacity_of_age(18) == "完全民事行为能力人"


# ---------------- 2. 事实抽取：只抽明说的，不补默认值 ----------------


def test_read_age_digits_and_chinese_numerals():
    assert read_age("我5岁的女儿").capacity == "无民事行为能力人"
    assert read_age("他五周岁").ages == (5,)


def test_read_age_absent_is_unknown():
    got = read_age("邻居把我家院子围墙砸了")
    assert got.ages == ()
    assert got.capacity is None and got.certain is False
    assert "未给出年龄" in got.note


def test_read_age_conflicting_ages_is_unknown():
    got = read_age("我5岁，对方15岁")
    assert got.certain is False and got.capacity is None
    assert "多个不同年龄" in got.note


def test_read_age_16_to_17_is_uncertain_not_guessed():
    got = read_age("17岁的孩子在打工时受伤")
    assert got.ages == (17,)
    assert got.certain is False and got.capacity is None
    assert "十六周岁" in got.note


def test_facts_never_infer_age_from_role():
    f = extract_facts("我女儿在舞蹈班被同班小朋友拉倒")
    assert f.ages == ()
    assert f.capacity is None
    assert f.unknown


def test_facts_extract_subjects_scenes_elements():
    f = extract_facts("5岁孩子在幼儿园被校外第三人撞伤，家长要求赔偿")
    assert f.capacity == "无民事行为能力人"
    assert "幼儿园" in f.scenes
    assert "第三人" in f.elements


# ---------------- 3. 条件必须逐字来自条文正文 ----------------


def test_conditions_are_literal_substrings_of_article_text():
    for no in (1198, 1199, 1200, 1201):
        text = _civil(no)["text"]
        assert all(t in text for t in conditions_of_text(text))
        assert all(t in text for t in element_terms_in(text))
        assert all(t in text for t in capacity_terms_in(text))


def test_1200_single_tier_and_1201_multi_tier():
    assert capacity_terms_in(_civil(1200)["text"]) == ("限制民事行为能力人",)
    both = set(capacity_terms_in(_civil(1201)["text"]))
    assert both == {"无民事行为能力人", "限制民事行为能力人"}
    assert "第三人" in element_terms_in(_civil(1201)["text"])


def test_reference_article_detection():
    assert is_reference_article("用人单位依照本法规定向劳动者支付经济补偿。")
    assert not is_reference_article(_civil(1199)["text"])


# ---------------- 4. 判定：五档语义 ----------------


def test_result_shape_covers_required_fields():
    res = evaluate("《民法典》#第1199条", _civil(1199)["text"], extract_facts("5岁孩子在幼儿园受伤"))
    assert tuple(res.to_dict()) == RESULT_FIELDS
    assert len(RESULT_FIELDS) == 8


def test_direct_when_all_conditions_matched():
    q = "5岁孩子在幼儿园、学校这类教育机构期间受伤，谁承担责任"
    res = evaluate("《民法典》#第1199条", _civil(1199)["text"], extract_facts(q))
    assert res.applicability is ApplicabilityLevel.DIRECT
    assert res.conflicts == () and res.unknown_conditions == ()
    assert res.matched_conditions and res.evidence


def test_possible_keeps_unknown_conditions_visible():
    q = "我5岁的女儿在幼儿园被同班小朋友拉倒"
    res = evaluate("《民法典》#第1199条", _civil(1199)["text"], extract_facts(q))
    assert res.applicability is ApplicabilityLevel.POSSIBLE
    assert res.matched_conditions and res.unknown_conditions
    assert res.conflicts == ()


def test_not_applicable_only_on_subject_tier_conflict():
    q = "5岁孩子在幼儿园受伤"
    res = evaluate("《民法典》#第1200条", _civil(1200)["text"], extract_facts(q))
    assert res.applicability is ApplicabilityLevel.NOT_APPLICABLE
    assert res.conflicts
    assert "限制民事行为能力人" in res.unmatched_conditions
    assert res.evidence


def test_multi_tier_article_never_hard_conflicts():
    res = evaluate("《民法典》#第1201条", _civil(1201)["text"], extract_facts("5岁孩子在幼儿园受伤"))
    assert res.applicability is not ApplicabilityLevel.NOT_APPLICABLE
    assert any("多个行为能力档位" in u for u in res.unknown_conditions)


def test_insufficient_when_no_fact_matches():
    res = evaluate("《民法典》#第1199条", _civil(1199)["text"], extract_facts("合同解除后押金怎么退"))
    assert res.applicability is ApplicabilityLevel.INSUFFICIENT
    assert res.conflicts == ()


def test_annotation_exclusion_is_the_only_other_hard_conflict():
    ann = AnnotationRecord(
        article_id="《劳动合同法》#第46条",
        excluded_subjects=("劳动者",),
        source="测试用核验记录",
        verification_status="verified",
        verified_by="tester",
    )
    res = evaluate(
        "《劳动合同法》#第46条",
        "用人单位依照本法规定向劳动者支付经济补偿。",
        extract_facts("劳动者要求用人单位支付经济补偿"),
        ann,
    )
    assert res.applicability is ApplicabilityLevel.NOT_APPLICABLE
    assert "劳动者" in res.unmatched_conditions


def test_reference_article_is_supporting_not_direct():
    text = "用人单位依照本法规定向劳动者支付经济补偿。"
    res = evaluate("X", text, extract_facts("用人单位向劳动者支付经济补偿"))
    assert res.applicability is ApplicabilityLevel.SUPPORTING


def test_evaluation_is_deterministic_pure_function():
    text = _civil(1199)["text"]
    facts = extract_facts("5岁孩子在幼儿园受伤")
    assert evaluate("X", text, facts) == evaluate("X", text, facts)


# ---------------- 5. 重排：只改顺序，不删候选 ----------------


def _cands():
    return [(f"《民法典》#第{no}条", _civil(no)["text"]) for no in (1200, 1199)]


def test_switch_defaults_off(monkeypatch):
    monkeypatch.delenv("CIVIL_QA_APPLICABILITY", raising=False)
    assert switch_on() is False
    assert switch_on({"CIVIL_QA_APPLICABILITY": "0"}) is False
    assert switch_on({"CIVIL_QA_APPLICABILITY": "on"}) is True


def test_rerank_off_is_identity(monkeypatch):
    monkeypatch.delenv("CIVIL_QA_APPLICABILITY", raising=False)
    cands = _cands()
    out = apply_rerank("5岁孩子在幼儿园、学校、教育机构期间受伤", cands)
    assert out == cands
    assert [c[0] for c in out] == [c[0] for c in cands]


def test_rerank_on_reorders_and_never_drops(monkeypatch):
    monkeypatch.setenv("CIVIL_QA_APPLICABILITY", "1")
    cands = _cands()
    out = apply_rerank("5岁孩子在幼儿园、学校、教育机构期间受伤", cands)
    assert len(out) == len(cands)
    assert {c[0] for c in out} == {c[0] for c in cands}, "只许重排，不许删除候选"
    assert [c[0] for c in out] != [c[0] for c in cands], "5 岁与第1200条档位相斥，必须被排后，否则开关没生效"
    assert out[0][0] == "《民法典》#第1199条"


def test_rank_signal_orders_direct_before_not_applicable():
    facts = extract_facts("5岁孩子在幼儿园、学校、教育机构期间受伤")
    a = evaluate("A", _civil(1199)["text"], facts)
    b = evaluate("B", _civil(1200)["text"], facts)
    sig = rank_signal([a, b])
    assert sig["A"] < sig["B"]


# ---------------- 6. 标注：只有人工核验过的才生效 ----------------


def test_load_annotations_accepts_only_verified_with_source(tmp_path):
    p = tmp_path / "ann.jsonl"
    rows = [
        {"article_id": "A", "verification_status": "pending", "source": "s", "verified_by": "b"},
        {"article_id": "B", "verification_status": "verified", "source": "", "verified_by": "b"},
        {"article_id": "C", "verification_status": "verified", "source": "第1201条原文", "verified_by": "法务"},
    ]
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\nnot json\n"
    p.write_text(body, encoding="utf-8")
    got = load_annotations(p)
    assert set(got) == {"C"}


def test_load_annotations_missing_file(tmp_path):
    assert load_annotations(tmp_path / "nope.jsonl") == {}


def test_checklist_contains_no_conclusions():
    cl = audit.build_checklist(_rows(), limit=50)
    assert cl
    assert all(r["verdict"] == "" and r["verified_by"] == "" for r in cl)
    md = audit.render_markdown(cl)
    assert "required_subjects" not in md
    assert "excluded_subjects" not in md


def test_checklist_covers_the_three_adjacent_articles():
    rows = [
        r
        for r in _rows()
        if r.get("law_abbr") == "民法典" and r.get("article_no") in {1199, 1200, 1201}
    ]
    cl = audit.build_checklist(rows)
    by_no = {r["article_no"]: r for r in cl}
    assert set(by_no) == {1199, 1200, 1201}
    assert set(by_no[1201]["terms"]) >= {"无民事行为能力人", "限制民事行为能力人", "第三人"}
    assert "第三人" in by_no[1201]["terms"]


# ---------------- 7. 硬约束：不碰协议层 ----------------


def test_new_modules_do_not_bypass_protocol_or_use_str_format():
    files = sorted((ROOT / "app" / "applicability").glob("*.py")) + [ROOT / "app" / "verify" / "chain.py"]
    assert files
    for f in files:
        src = f.read_text(encoding="utf-8")
        assert ".format(" not in src, f"{f.name} 不得使用 str.format"
        assert "loop.protocol" not in src, f"{f.name} 不得另立工具白名单来源"
        assert "{{TOOLS}}" not in src, f"{f.name} 不得自行渲染提示词"
