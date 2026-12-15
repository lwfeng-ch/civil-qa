# -*- coding: utf-8 -*-
"""法域路由（M3a）回归守卫：剔除保序、低置信不干预、司法解释同法域。

为什么这些用例重要
------------------
1. **禁止重排是红线**（spec 1.4.2）：kept 相对顺序必须与 candidates 完全一致，
   否则等于变相重排序（被实测否决的方向）；
2. **宁可不过滤，不误过滤**：占比 <0.5 直通（understanding 存量弱点：
   保险/著作权跑偏先例正是靠低置信保护兜底）；
3. **民法典司法解释不误删**：SC 题的正确依据多为司法解释，把它当独立法域
   会把正确条文过滤掉。
"""
from __future__ import annotations

from app.loop import domain_routing as dr


class FakeIntent:
    def __init__(self, domains):
        self.domains = domains


def _ev(eid, law):
    return type("E", (), {"id": eid, "law": law})()


def _cands():
    return [
        {"evidence": _ev("《民法典》#第586条", "中华人民共和国民法典")},
        {"evidence": _ev("《保险法》#第46条", "中华人民共和国保险法")},
        {"evidence": _ev("《著作权法》#第44条", "中华人民共和国著作权法")},
        {"evidence": _ev("《民法典》#第577条", "中华人民共和国民法典")},
    ]


# ---------------------------------------------------------------- 域标签归一

def test_domain_label_civil_code_family():
    assert dr.domain_label("中华人民共和国民法典") == "civil_code"
    # 民法典司法解释 → 同法域（依附对应编）
    assert dr.domain_label(
        "最高人民法院关于适用《中华人民共和国民法典》合同编通则若干问题的解释"
    ) == "civil_code"
    # 单行法 → 独立标签
    assert dr.domain_label("中华人民共和国保险法") == "中华人民共和国保险法"
    assert dr.domain_label("中华人民共和国著作权法") == "中华人民共和国著作权法"
    assert dr.domain_label("") == "unknown"


# ---------------------------------------------------------------- 路由行为

def test_route_removes_cross_domain_and_preserves_order():
    """保险/著作权跑偏先例：他法域候选被剔除，kept 保序（禁止重排）。"""
    intent = FakeIntent([("合同编", 8.0), ("物权编", 2.0)])
    r = dr.route_observation(intent, _cands())
    assert r.reason == "routed"
    assert [c["evidence"].id for c in r.kept] == [
        "《民法典》#第586条", "《民法典》#第577条",
    ]
    assert [f[0] for f in r.filtered] == ["《保险法》#第46条", "《著作权法》#第44条"]


def test_route_no_intervention_when_ratio_below_threshold():
    """占比 0.4 → 不干预 + reason=domain_confidence_low（宁可不过滤）。"""
    intent = FakeIntent([("合同编", 4.0), ("侵权责任编", 3.0), ("物权编", 3.0)])
    r = dr.route_observation(intent, _cands())
    assert r.reason == "domain_confidence_low"
    assert len(r.kept) == 4  # 全保留
    assert r.filtered == []


def test_route_no_intervention_when_tied_top():
    """最高分并列 → 不干预（唯一性要求）。"""
    intent = FakeIntent([("合同编", 5.0), ("物权编", 5.0)])
    r = dr.route_observation(intent, _cands())
    assert r.reason == "domain_confidence_low"
    assert len(r.kept) == 4


def test_route_empty_candidates():
    """空 candidates → 空 kept + domain_ambiguous。"""
    r = dr.route_observation(FakeIntent([("合同编", 8.0)]), [])
    assert r.reason == "domain_ambiguous"
    assert r.kept == []


def test_route_no_domains_ambiguous():
    intent = FakeIntent([])
    r = dr.route_observation(intent, _cands())
    assert r.reason == "domain_ambiguous"
    assert len(r.kept) == 4


def test_route_keeps_judicial_interpretation():
    """民法典司法解释（合同编通则解释）→ 同法域不剔除。"""
    intent = FakeIntent([("合同编", 8.0), ("物权编", 2.0)])
    cands = [
        {"evidence": _ev("《合同编通则解释》#第65条",
                         "最高人民法院关于适用《中华人民共和国民法典》合同编通则若干问题的解释")},
    ]
    r = dr.route_observation(intent, cands)
    assert r.reason == "routed"
    assert len(r.kept) == 1
    assert r.filtered == []


def test_route_deterministic():
    intent = FakeIntent([("合同编", 8.0), ("物权编", 2.0)])
    c = _cands()
    r1 = dr.route_observation(intent, c)
    r2 = dr.route_observation(intent, c)
    assert [x["evidence"].id for x in r1.kept] == [x["evidence"].id for x in r2.kept]
    assert r1.filtered == r2.filtered
    assert r1.reason == r2.reason


def test_route_boundary_ratio_exact_05():
    """占比恰为 0.5（阈值闭区间）→ 路由生效。"""
    intent = FakeIntent([("合同编", 5.0), ("物权编", 5.0)])  # 并列 → confidence_low
    r = dr.route_observation(intent, _cands())
    assert r.reason == "domain_confidence_low"
    intent2 = FakeIntent([("合同编", 5.0), ("物权编", 4.0), ("总则", 1.0)])
    r2 = dr.route_observation(intent2, _cands())
    # 5/10 = 0.5 → 可判定
    assert r2.reason == "routed"


# ---------------------------------------------------------------- 开关默认关

def test_switch_default_off(monkeypatch):
    monkeypatch.delenv(dr.SWITCH_ENV, raising=False)
    assert dr.switch_on() is False
    monkeypatch.setenv(dr.SWITCH_ENV, "1")
    assert dr.switch_on() is True