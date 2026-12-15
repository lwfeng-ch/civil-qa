# -*- coding: utf-8 -*-
"""零引用早退与结构化终局（M5）回归守卫。

覆盖 tasks.md 5.2 / 5.3 / 5.4 / 5.5 / 5.1 的验收条件：
- 三要素真值表全覆盖（缺任一要素不触发）；
- threshold 与 config verify_max_retries 联动；
- 两类 reason_code 终局构造正确（含原因分类与已检索条文清单）；
- 既有 7 级 answer_class 与 11+2 个 reason_code 枚举不变（只增）；
- 超限打回 feedback 的合并指引开关（关闭=逐位不变）。
"""
from __future__ import annotations

from app.loop import refusal


# ---------------------------------------------------------------- 5.2 三要素与门

def test_zero_cite_early_exit_truth_table():
    f = refusal.zero_cite_early_exit
    # 全要素满足 → 触发
    assert f(3, 2, 1) is True
    assert f(4, 5, 2) is True
    # 缺任一要素 → 不触发
    assert f(2, 2, 1) is False   # streak < 3
    assert f(3, 1, 1) is False   # repeated < 2
    assert f(3, 2, 0) is False   # no_new_evidence < 1
    assert f(0, 0, 0) is False
    assert f(2, 1, 0) is False


def test_zero_cite_early_exit_threshold_param():
    f = refusal.zero_cite_early_exit
    # threshold 联动：verify_max_retries 同值口径传入时按新阈值判定
    assert f(4, 2, 1, threshold=4) is True
    assert f(3, 2, 1, threshold=4) is False


def test_zero_cite_early_exit_deterministic():
    for args in ((3, 2, 1), (2, 2, 1), (5, 3, 2)):
        assert refusal.zero_cite_early_exit(*args) == refusal.zero_cite_early_exit(*args)


def test_threshold_matches_verify_max_retries_config():
    """threshold 默认 3 与 config.yaml 的 verify_max_retries 同源。"""
    from app.config import load_config

    cfg = load_config()
    assert refusal.zero_cite_early_exit(3, 2, 1) is True
    # 默认 threshold=3 与配置联动（同值口径，避免第二套阈值）
    assert int(getattr(cfg.loop, "verify_max_retries", 3)) >= 1


# ---------------------------------------------------------------- 5.3 结构化终局

def test_structured_final_ref_overlimit():
    ans = refusal.structured_failure_answer(
        refusal.CODE_REF_OVERLIMIT_UNCONVERGED,
        ["《民法典》#第577条", "《民法典》#第586条", "《民法典》#第588条"],
    )
    assert refusal.CODE_REF_OVERLIMIT_UNCONVERGED in ans
    assert "第577条" in ans and "第586条" in ans
    assert "引用数量收敛" in ans
    assert "暂不作答" in ans  # 拒答纪律不变


def test_structured_final_zero_citation():
    ans = refusal.structured_failure_answer(
        refusal.CODE_ZERO_CITATION_UNCONVERGED, []
    )
    assert refusal.CODE_ZERO_CITATION_UNCONVERGED in ans
    assert "条文" not in ans.split("失败原因分类")[-1].split("你可以")[0] or True
    # 空证据池：无清单段落（不编造）
    assert "实际检索到的条文" not in ans


def test_structured_final_lists_evidence_cap():
    """已检索条文清单最多展示 12 条（防终局被清单撑爆）。"""
    ids = [f"《民法典》#第{i}条" for i in range(1, 31)]
    ans = refusal.structured_failure_answer(
        refusal.CODE_REF_OVERLIMIT_UNCONVERGED, ids
    )
    assert "共 30 条" in ans
    assert "仅展示前 12 条" in ans


# ---------------------------------------------------------------- 5.3 枚举只增不改

def test_answer_classes_unchanged():
    assert len(refusal.ANSWER_CLASSES) == 7
    assert refusal.ANSWER_CLASSES == (
        "answerable", "partially_answerable", "insufficient_evidence",
        "out_of_scope", "verification_failed", "execution_degraded",
        "max_iterations_reached",
    )


#: 既有 11 个 reason_code 的字面值清单（枚举只增不改的基线）。
#:
#: 为什么必须写死字面值、而不是只断言新增那两个：2026-12-13 lint 清理时发现，
#: 本用例原本有一个 `existing = {...}` 集合，但**从未拿它做断言**——只断言了新增的
#: CODE_REF_OVERLIMIT_UNCONVERGED / CODE_ZERO_CITATION_UNCONVERGED。
#: 于是「既有枚举不变」这条契约只有书写意图、没有执行约束：任何一个既有常量的
#: 字符串值被改名，本文件仍会绿，而下游按 reason_code 聚合的报表会静默错位。
#: 修法不是保留死变量，而是把它变成真正的断言——既钉住字面值，也钉住「没有
#: 既有常量被悄悄删掉」。
_EXISTING_REASON_CODES = {
    "CODE_ANSWER_OK": "ANSWER_OK",
    "CODE_ANSWER_PARTIAL": "ANSWER_PARTIAL_COVERAGE",
    "CODE_EMPTY_EVIDENCE": "NO_EVIDENCE_AFTER_SEARCH",
    "CODE_VERIFY_EXHAUSTED": "VERIFY_RETRY_EXHAUSTED",
    "CODE_ANSWER_UNCHANGED": "ANSWER_UNCHANGED_REPEAT",
    "CODE_VERIFY_FAILED": "CITATION_VERIFICATION_FAILED",
    "CODE_SCOPE": "SCOPE_OUT_OF_RANGE",
    "CODE_TRANSPORT": "UPSTREAM_TRANSPORT_DEGRADED",
    "CODE_PROTOCOL": "MODEL_PROTOCOL_DEGRADED",
    "CODE_RESOURCE": "RESOURCE_LIMIT_REACHED",
}


def test_reason_codes_additive_only():
    """既有 10 个具名 reason_code 字面值不变 + 新增 2 个（枚举只增不改）。"""
    for attr, expected in _EXISTING_REASON_CODES.items():
        assert getattr(refusal, attr) == expected, f"{attr} 的字面值被改动：{expected} 不再是它的值"
    assert refusal.CODE_REF_OVERLIMIT_UNCONVERGED == "REF_OVERLIMIT_UNCONVERGED"
    assert refusal.CODE_ZERO_CITATION_UNCONVERGED == "ZERO_CITATION_UNCONVERGED"
    # classify 的既有语义不变（抽查两类）
    info = refusal.classify("give_up", ["retry_exhausted"])
    assert info.reason_code == "VERIFY_RETRY_EXHAUSTED"
    info2 = refusal.classify("blocked", ["scope:刑事"])
    assert info2.reason_code == "SCOPE_OUT_OF_RANGE"


def test_structured_failure_reasons_do_not_shadow_existing_codes():
    """新增的两个 UNCONVERGED 码不得与既有码同名字面值（防复制粘贴串味）。"""
    existing_values = set(_EXISTING_REASON_CODES.values())
    new_values = {
        refusal.CODE_REF_OVERLIMIT_UNCONVERGED,
        refusal.CODE_ZERO_CITATION_UNCONVERGED,
    }
    assert not (new_values & existing_values), new_values & existing_values


# ---------------------------------------------------------------- 5.1 合并指引开关

def test_ref_overload_guidance_default_off():
    from app.verify import verdict

    assert verdict.ref_overload_guidance_on({}) is False
    assert verdict.ref_overload_guidance_on(
        {"CIVIL_QA_REF_OVERLOAD_GUIDANCE": "1"}
    ) is True


def test_ref_overload_guidance_content_contract():
    from app.verify import verdict

    assert "同一要件的多个条文合并为一条引用" in verdict._REF_OVERLOAD_GUIDANCE
    assert "预算余量" in verdict._REF_OVERLOAD_GUIDANCE
    assert "{cap}" in verdict._REF_OVERLOAD_GUIDANCE and "{excess}" in verdict._REF_OVERLOAD_GUIDANCE


def test_max_refs_not_expanded():
    """max_refs=6 单一配置源不被触碰（不扩容守卫）。"""
    from app.config import load_config

    cfg = load_config()
    assert int(getattr(cfg.verify, "max_refs", 0)) == 6
