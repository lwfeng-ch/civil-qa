# -*- coding: utf-8 -*-
"""法域路由「加法引导」守卫（2026-12-13）：T34 真因修复的回归网。

背景（`reports/最终实验总结-7.5-2026-11-25.md` §4.2）
--------------------------------------------------
T34「配音公司把有声书录音喂给 AI 做语音包」，gold 要《民法典》#第1023条。
只做「减法剔除」时，著作权法条文被删掉后模型手里也没有 1023 条的正向指引，
答案是零引用 give_up 或整段跑偏。剔除只回答「不要看什么」，
没回答「该看什么」——本文件钉住的正是这后半句。

三条纪律各配断言
----------------
1. **只加分，不重排**：注入条目一律追加在 kept 之后，kept 相对顺序不变
   （spec 1.4.2 红线：任何候选重排序都不得进入本需求）；
2. **减法仍是减法**：跨部门候选被剔除、司法解释不被误删——升级不许把旧行为改掉；
3. **失败兜底**：剔除后可用候选 < MIN_KEPT 时回退不过滤（宁可不过滤，不误过滤），
   编内复召回为空时只做减法（可逆，行为退回升级前）。
"""
from __future__ import annotations

from app.loop import domain_routing as dr


class FakeIntent:
    def __init__(self, domains, chapters=None, question="", matched_terms=None):
        self.domains = domains
        self.chapters = chapters or []
        self.question = question
        self.matched_terms = matched_terms or {}


def _ev(eid, law):
    return type("E", (), {"id": eid, "law": law})()


def _cands():
    """T34 的真实形态：检索 top10 全是著作权法，民法典只剩 2 条。"""
    return [
        {"evidence": _ev("《著作权法》#第44条", "中华人民共和国著作权法")},
        {"evidence": _ev("《著作权法》#第53条", "中华人民共和国著作权法")},
        {"evidence": _ev("《民法典》#第1019条", "中华人民共和国民法典")},
        {"evidence": _ev("《著作权法》#第52条", "中华人民共和国著作权法")},
        {"evidence": _ev("《民法典》#第1182条", "中华人民共和国民法典")},
    ]


def _inj():
    return [
        {"evidence": _ev("《民法典》#第1021条", "中华人民共和国民法典")},
        {"evidence": _ev("《民法典》#第1023条", "中华人民共和国民法典")},
        {"evidence": _ev("《民法典》#第1018条", "中华人民共和国民法典")},
    ]


# ---------------------------------------------------------------- 加法引导：只追加

def test_injection_appended_after_kept_and_kept_order_unchanged():
    """注入条目追加在 kept 之后；kept 相对顺序与 candidates 完全一致（禁止重排）。"""
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    r = dr.route_observation(intent, _cands(), _inj(), min_kept=dr.MIN_KEPT)
    ids = [c["evidence"].id for c in r.kept]
    assert r.reason == "routed"
    # 前两条是原本就同法域的候选，顺序原样；注入的三条接在后面
    assert ids[:2] == ["《民法典》#第1019条", "《民法典》#第1182条"]
    assert ids[2:] == ["《民法典》#第1021条", "《民法典》#第1023条", "《民法典》#第1018条"]
    assert r.injected == (
        "《民法典》#第1021条", "《民法典》#第1023条", "《民法典》#第1018条",
    )


def test_injection_deduped_against_kept():
    """已在 kept 里的条号不得重复注入（同一证据块出现两次会撑上下文）。"""
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    inj = [{"evidence": _ev("《民法典》#第1019条", "中华人民共和国民法典")}]
    r = dr.route_observation(intent, _cands(), inj, min_kept=dr.MIN_KEPT)
    ids = [c["evidence"].id for c in r.kept]
    assert ids.count("《民法典》#第1019条") == 1
    assert r.injected == ()


def test_injection_rejects_cross_domain_candidates():
    """注入通道不是后门：跨部门候选即使被误传进来也不得追加。"""
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    inj = [{"evidence": _ev("《著作权法》#第39条", "中华人民共和国著作权法")}]
    r = dr.route_observation(intent, _cands(), inj, min_kept=dr.MIN_KEPT)
    assert "《著作权法》#第39条" not in [c["evidence"].id for c in r.kept]
    assert r.injected == ()


def test_empty_candidates_still_yield_injection():
    """候选为空（检索只召回了跨部门法，剔完就空）时，注入仍是合法起点。

    这一形态是本模块存在的理由：空回填会让模型以为本轮什么都没检索到。
    """
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    r = dr.route_observation(intent, [], _inj())
    assert [c["evidence"].id for c in r.kept] == [
        "《民法典》#第1021条", "《民法典》#第1023条", "《民法典》#第1018条",
    ]
    assert r.reason == "domain_ambiguous"


# ---------------------------------------------------------------- 减法仍是减法

def test_subtraction_still_removes_cross_domain():
    """升级不许把旧行为改掉：跨部门候选照样剔除并留痕。"""
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    r = dr.route_observation(intent, _cands(), _inj(), min_kept=dr.MIN_KEPT)
    assert [f[0] for f in r.filtered] == [
        "《著作权法》#第44条", "《著作权法》#第53条", "《著作权法》#第52条",
    ]


def test_judicial_interpretation_not_filtered_with_injection():
    """民法典司法解释同法域，注入通道不得把它挤掉。"""
    intent = FakeIntent([("合同编", 8.0), ("物权编", 2.0)])
    cands = [
        {"evidence": _ev("《合同编通则解释》#第65条",
                         "最高人民法院关于适用《中华人民共和国民法典》合同编通则若干问题的解释")},
    ]
    r = dr.route_observation(intent, cands, [], min_kept=dr.MIN_KEPT)
    assert r.reason == "routed"
    assert len(r.kept) == 1
    assert r.filtered == []


# ---------------------------------------------------------------- 失败兜底

def test_sparse_fallback_unfilters_when_kept_below_min():
    """剔除后可用候选 < MIN_KEPT → 回退不过滤（宁可不过滤，不误过滤）。

    这是原实现未覆盖的情形：判定明确但删多了。T34 的 10 条候选里若有 9 条
    是著作权法，剔完只剩 1 条，回填就废了。
    """
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    cands = [
        {"evidence": _ev("《著作权法》#第44条", "中华人民共和国著作权法")},
        {"evidence": _ev("《民法典》#第1019条", "中华人民共和国民法典")},
    ]
    r = dr.route_observation(intent, cands, [], min_kept=dr.MIN_KEPT)
    assert r.reason == "domain_sparse_fallback"
    assert len(r.kept) == 2  # 跨部门候选被还回去了
    assert r.filtered == []


def test_sparse_fallback_keeps_injection():
    """兜底回退的是「剔除」，不是「注入」：注入把候选数补够时就不必回退。

    这条钉住加法引导的第二重价值：T34 的形态是 10 条候选里 9 条跨部门，
    剔除后若干净候选不足，原本必须整段回退（等于放弃法域约束）。有了编内复召回，
    干净候选由「本已同法域的残余」+「编内复召回」共同计数，够 3 条就仍可路由。
    """
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    cands = [{"evidence": _ev("《著作权法》#第44条", "中华人民共和国著作权法")}]
    r = dr.route_observation(intent, cands, _inj(), min_kept=dr.MIN_KEPT)
    # 0 条同法域残余 + 3 条注入 = 3，达到 MIN_KEPT → 仍然路由（不回退）
    assert r.reason == "routed"
    assert [f[0] for f in r.filtered] == ["《著作权法》#第44条"]
    assert [c["evidence"].id for c in r.kept] == [
        "《民法典》#第1021条", "《民法典》#第1023条", "《民法典》#第1018条",
    ]
    assert len(r.injected) == 3


def test_sparse_fallback_when_injection_cannot_rescue():
    """注入也补不够 MIN_KEPT 时，回退不过滤（跨部门候选还回去）。"""
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    cands = [{"evidence": _ev("《著作权法》#第44条", "中华人民共和国著作权法")}]
    one = [{"evidence": _ev("《民法典》#第1023条", "中华人民共和国民法典")}]
    r = dr.route_observation(intent, cands, one, min_kept=dr.MIN_KEPT)
    assert r.reason == "domain_sparse_fallback"
    ids = [c["evidence"].id for c in r.kept]
    assert ids[0] == "《著作权法》#第44条"  # 跨部门候选被还回去了
    assert "《民法典》#第1023条" in ids  # 注入条目仍然保留
    assert r.filtered == []


def test_no_spurious_fallback_when_nothing_filtered():
    """候选本来就少、但什么也没剔除时不得「回退」——那是空操作，只会污染 trace 口径。"""
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    cands = [
        {"evidence": _ev("《民法典》#第1019条", "中华人民共和国民法典")},
        {"evidence": _ev("《民法典》#第1182条", "中华人民共和国民法典")},
    ]
    r = dr.route_observation(intent, cands, [], min_kept=dr.MIN_KEPT)
    assert r.reason == "routed"
    assert len(r.kept) == 2


def test_min_kept_default_zero_preserves_legacy_contract():
    """不传 min_kept（默认 0）= 不启用兜底，行为与升级前逐位相同。

    既有守卫用例（tests/test_domain_routing.py）用小样本断言「路由会剔跨部门」，
    其语义是「判定明确就该剔」，不是「样本只有 2 条也剔」。新兜底必须是显式参数，
    否则等于悄悄改写了旧契约。
    """
    intent = FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])
    cands = [
        {"evidence": _ev("《著作权法》#第44条", "中华人民共和国著作权法")},
        {"evidence": _ev("《民法典》#第1019条", "中华人民共和国民法典")},
    ]
    r = dr.route_observation(intent, cands)
    assert r.reason == "routed"
    assert len(r.kept) == 1
    assert r.filtered == [("《著作权法》#第44条", "中华人民共和国著作权法")]


# ---------------------------------------------------------------- 注入开关

def test_inject_switch_default_on(monkeypatch):
    """加法引导默认开；显式置 0 才退回纯减法（用于与 7.5 历史结果单变量对照）。"""
    monkeypatch.delenv(dr.INJECT_ENV, raising=False)
    assert dr.inject_on() is True
    for v in ("0", "false", "off", "no", "FALSE"):
        monkeypatch.setenv(dr.INJECT_ENV, v)
        assert dr.inject_on() is False, v
    monkeypatch.setenv(dr.INJECT_ENV, "1")
    assert dr.inject_on() is True


def test_recall_in_focus_off_when_inject_disabled(monkeypatch):
    """纯减法模式（INJECT=0）下编内复召回必须直接返回空，不构建任何查询。"""
    monkeypatch.setenv(dr.INJECT_ENV, "0")
    intent = FakeIntent([("人格权编", 3.15)], question="配音公司把录音喂给AI")

    class _BoomRetriever:
        @property
        def articles(self):
            raise AssertionError("纯减法模式不得触碰检索器")

    assert dr.recall_in_focus(_BoomRetriever(), intent) == []


# ---------------------------------------------------------------- 争点法域判定

def test_focus_part_requires_ratio_and_uniqueness():
    """复用既有争点判定：占比 ≥0.5 且唯一才算可判定（否则返回 None）。"""
    assert dr.focus_part(FakeIntent([("人格权编", 3.15), ("侵权责任编", 1.0)])) == "人格权编"
    # 占比 0.4 → 不可判定
    assert dr.focus_part(
        FakeIntent([("合同编", 4.0), ("侵权责任编", 3.0), ("物权编", 3.0)])
    ) is None
    # 并列最高 → 不可判定
    assert dr.focus_part(FakeIntent([("合同编", 5.0), ("物权编", 5.0)])) is None
    # 无域名 → 不可判定
    assert dr.focus_part(FakeIntent([])) is None


def test_recall_in_focus_returns_empty_without_index():
    """检索器缺 bm25/articles 时静默返回空（旁路纪律：不许拖垮主链路）。"""
    intent = FakeIntent([("人格权编", 3.15)], question="配音公司把录音喂给AI")
    assert dr.recall_in_focus(object(), intent) == []
