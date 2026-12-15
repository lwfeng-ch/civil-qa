# -*- coding: utf-8 -*-
"""「未识别出明确案由」必须只有一个事实源，且文案与检索行为一致。

缺陷（2026-12-15 定位）
-----------------------
同一件事被**三处各自推断**，口径互不相同：

  1. `retrieval/hybrid._prior`  —— 判据「`intent.domains` 非空」；
  2. `loop/domain_routing.focus_part` —— 判据「top 占比 ≥0.5 且不并列」；
  3. `web/src/views/Chat.vue`  —— 判据「`domains.length` 是否为 0」。

后果是可观测的：题面「楼上装修噪音扰民怎么办」的 `domains` 命中物权编、
章命中「相邻关系」，**章先验实际生效**（检索确实按相邻关系加权了），
但因为编先验没生效，界面打印「未识别出明确案由，按通用检索处理」——
而后端**根本没有「通用检索」这个分支**，它只是「不加编先验」。
于是「系统凭什么检索」在界面上无法复核。

同时 `domain_routing` 与 `understanding` 各自写了一个 `0.5` 阈值常量：
改一处、漏一处就静默漂移。

本文件钉住：
  - `focus_domain` 是唯一判据实现，`domain_routing.focus_part` 纯转发；
  - 阈值常量只有一个来源；
  - `QueryIntent.route` 三态与**真实的加权行为**一一对应；
  - `route` 进 `to_dict`（前端据此出文案）。
"""
from __future__ import annotations

import pytest

from app.loop import domain_routing
from app.retrieval.understanding import (
    DOMAIN_RATIO_THRESHOLD,
    QueryIntent,
    analyze,
    focus_domain,
)


# ------------------------------------------------------- 单一事实源


def test_threshold_has_single_source():
    """两个模块的阈值必须是同一个对象，不能各写一个字面量 0.5。"""
    assert domain_routing.DOMAIN_RATIO_THRESHOLD is DOMAIN_RATIO_THRESHOLD


def test_focus_part_is_pure_forwarding(monkeypatch):
    """`domain_routing.focus_part` 必须是纯转发：判据只有一份实现。"""
    calls: list[object] = []

    def _spy(intent):
        calls.append(intent)
        return "合同编"

    monkeypatch.setattr(domain_routing, "_focus_domain", _spy)
    sentinel = QueryIntent(question="x", domains=[("合同编", 3.0)])
    assert domain_routing.focus_part(sentinel) == "合同编"
    assert calls == [sentinel]


def test_focus_domain_threshold_and_tie():
    """阈值与并列判定：与改造前 `focus_part` 逐条相同。"""
    # 占比 0.4 < 0.5 → 不可判定
    assert focus_domain(QueryIntent(question="x", domains=[("合同编", 0.4), ("物权编", 0.6)])) is None
    # 并列最高 → 不可判定（宁可不过滤）
    assert focus_domain(QueryIntent(question="x", domains=[("合同编", 1.0), ("物权编", 1.0)])) is None
    # 明确且不并列 → 可判定
    assert focus_domain(QueryIntent(question="x", domains=[("合同编", 3.0), ("物权编", 1.0)])) == "合同编"
    # 无域 → None
    assert focus_domain(QueryIntent(question="x")) is None
    assert focus_domain(None) is None


# --------------------------------------------------------- route 三态


@pytest.mark.parametrize(
    "question,expected",
    [
        # 编 + 章都有 → 编先验生效
        ("房东不退押金怎么办？", "focused"),
        ("我和老婆离婚房子怎么分", "focused"),
        ("狗咬人谁赔", "focused"),
        # 既无编也无章 → 真正的「通用检索」
        ("你好", "generic"),
    ],
)
def test_route_matches_domain_signal(question, expected):
    assert analyze(question).route == expected


def test_route_chapter_only_when_domain_missing_but_chapter_hit():
    """只有章线索时必须报 `chapter_only`，而不是 `generic`。

    这正是旧文案撒谎的形态：章先验生效了，界面却说「通用检索」。
    """
    intent = QueryIntent(question="x", chapter_scores={"相邻关系": 1.2}, chapters=["相邻关系"])
    assert intent.route == "chapter_only"
    # 反向：真 generic 不能有章线索
    assert QueryIntent(question="x").route == "generic"


def test_route_agrees_with_prior_activation():
    """`route != generic` ⟺ 「检索层至少会加一种先验」。

    这是本改动最核心的契约：界面所说的路由，必须和 `hybrid._prior` 真正做的事一致。
    `_prior` 的两个门槛是「domains 非空」与「chapters 命中章」，这里用同一个
    QueryIntent 直接比对，而不是另算一遍。
    """
    for q in ["房东不退押金怎么办？", "你好", "楼上装修噪音扰民怎么办？", "怎么写遗嘱"]:
        it = analyze(q)
        would_weight = bool(it.domains) or bool(it.chapters)
        assert (it.route != "generic") is would_weight, q


def test_route_is_in_to_dict():
    """前端与 trace 都读 `to_dict()`：`route` 必须在里面，否则改了也没人用。"""
    d = analyze("房东不退押金怎么办？").to_dict()
    assert d["route"] in {"focused", "chapter_only", "generic"}
    assert d["route"] == "focused"


def test_to_dict_keeps_legacy_keys():
    """新增 `route` 不得改变既有键（历史轨迹 diff 与外部消费者依赖它们）。"""
    d = analyze("房东不退押金怎么办？").to_dict()
    legacy = {
        "question", "domains", "chapters", "chapter_scores", "top_domain",
        "confidence", "explicit_articles", "procedural", "matched_terms",
    }
    assert legacy <= set(d)
    assert set(d) == legacy | {"route"}


def test_route_is_stable_across_repeated_calls():
    """纯函数：同输入恒同输出（确定性判定不得依赖时间/顺序）。"""
    q = "楼上装修噪音扰民怎么办"
    assert len({analyze(q).route for _ in range(5)}) == 1
