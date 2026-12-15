# -*- coding: utf-8 -*-
"""剥离悬空引用后，答案里不得留下可见破洞。

缺陷（2026-12-15 实测复现）
---------------------------
`_strip_refs` 做的是**字符串替换**，而 `raws` 里既有正文写法
`《民法典》第577条`，也有标签里的 id `《民法典》#第577条`。
当后者的原文出现在 `<ref id="…"/>` 的**属性值**里时，替换会把属性值打成空串：

    输入：`法院可能不予支持（<ref id="《民法典》#第1165条"/>）。`
    输出：`法院可能不予支持（<ref id=""/>）。`

前端 `renderAnswer` 把它渲染成空条号的按钮或裸 `（）`，
于是「通过核验」的答案里出现**用户可见的破洞**——
这比剥离本身更伤可信度：界面说「通过」，正文却有坏标签。

本文件钉住：空 id 的 ref 标签与成对变空的括号都必须被清掉，
而有内容的标签、有内容的括号**一个字都不能动**。
"""
from __future__ import annotations

import pytest

from app.verify.verdict import _strip_refs


def test_empty_ref_tag_is_removed():
    """属性被打空的 ref 标签必须整段删掉（它指向不了任何条文）。"""
    out = _strip_refs('结论。依据<ref id="《民法典》#第1165条"/>。', ["《民法典》#第1165条"])
    assert out == "结论。依据。"
    assert '<ref id=""' not in out


def test_empty_paren_is_removed():
    """引用被删后成对变空的括号，连括号一起删（不留 `（）`）。"""
    out = _strip_refs("法院可能不予支持（<ref id=\"《民法典》#第1165条\"/>）。", ["《民法典》#第1165条"])
    assert out == "法院可能不予支持。"
    assert "（）" not in out
    assert "()" not in out


def test_halfwidth_empty_paren_is_removed():
    out = _strip_refs("见( <ref id=\"X#第9条\"/> ).", ["X#第9条"])
    assert out == "见."


def test_trailing_punct_inside_paren_is_removed():
    """括号里只剩悬挂标点时必须清掉——括号不空，空括号规则救不到。

    实测（2026-12-15 Web 端验收）：`（诉讼时效三年，<ref …/>）` 剥离后
    变成 `（诉讼时效三年，）`，是「通过核验」的答案里可见的语法破洞。
    """
    out = _strip_refs(
        "请求返还押金及利息（诉讼时效三年，<ref id=\"《民法典》#第188条\"/>）。",
        ["《民法典》#第188条"],
    )
    assert out == "请求返还押金及利息（诉讼时效三年）。"
    assert "，）" not in out


def test_normal_paren_punctuation_kept():
    """括号内的正常顿号（并列项）不许被误删——只清「紧贴右括号」的那一个。"""
    assert _strip_refs("（甲、乙、丙）保持不变。", []) == "（甲、乙、丙）保持不变。"


def test_real_paren_content_is_preserved():
    """有内容的括号不许被误删——清理必须是「成对且为空」才触发。"""
    text = "依照《民法典》第577条（违约责任）<ref id=\"《民法典》#第577条\"/>，可主张。"
    out = _strip_refs(text, ["《民法典》#第577条"])
    assert "（违约责任）" in out
    assert out == "依照《民法典》第577条（违约责任），可主张。"


def test_non_empty_ref_tags_untouched():
    """有 id 的标签一个字都不能动（剥离只针对指定的那些）。"""
    text = '保留<ref id="《民法典》#第1条"/>。'
    assert _strip_refs(text, []) == text


def test_dangling_connective_cleanup_still_works():
    """P-4 的连接词收尾不得因为本次改动而失效。"""
    out = _strip_refs("甲和乙<ref id=\"X#第9条\"/>，丙。", ["X#第9条"])
    assert out == "甲和乙，丙。"


@pytest.mark.parametrize(
    "text,raws,forbidden",
    [
        ('a<ref id="《民法典》#第1条"/>b', ["《民法典》#第1条"], '<ref id=""'),
        ('a（<ref id="X#第2条"/>）b', ["X#第2条"], "（）"),
    ],
)
def test_no_visible_holes_in_output(text, raws, forbidden):
    """通用不变量：剥离后的正文里不得出现「空标签」或「空括号」这两种破洞。"""
    assert forbidden not in _strip_refs(text, raws)
