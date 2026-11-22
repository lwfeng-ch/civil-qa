# -*- coding: utf-8 -*-
"""多轮 history 剥离 <ref> 标记（P0-2）。

取证（reports/diagnose-multi-turns-2026-11-07.md §四）：multi 5/5 题第 1 轮 pass、
第 2 轮全 degraded，唯一差异是 history 含第 1 轮答案的 `<ref id="..."/>` 标签——
标签进入后续轮上下文后，模型模仿/续写时更容易输出非法 JSON。
第 2 轮只需知道「上轮答了什么」，不需要引用标记；前端引用列表来自结构化
citations 字段，不受剥离影响。
"""
from __future__ import annotations

import pytest

from app.verify.verdict import strip_ref_tags


class TestStripRefTags:
    def test_tag_removed(self):
        assert strip_ref_tags('甲应当继续履行<ref id="《民法典》#第577条"/>合同。') == "甲应当继续履行合同。"

    def test_text_form_kept(self):
        # 正文文本写法保留（用户端展示语义；锚定层仍可识别）
        assert strip_ref_tags("依据《民法典》第577条，甲应担责。") == "依据《民法典》第577条，甲应担责。"

    def test_empty(self):
        assert strip_ref_tags("") == ""

    def test_multiple_tags_removed(self):
        raw = '甲违约<ref id="《民法典》#第577条"/>，乙可主张<ref id="《民法典》#第186条"/>赔偿。'
        assert strip_ref_tags(raw) == "甲违约，乙可主张赔偿。"


class _Security:
    def __init__(self, mask_pii: bool) -> None:
        self.mask_pii = mask_pii


class _Cfg:
    def __init__(self, mask_pii: bool) -> None:
        self.security = _Security(mask_pii)


class TestChatMaskHistory:
    """chat.py `_mask_history`：剥离 <ref/> 必须无条件执行，不随 PII 开关。

    现状缺陷：PII 关闭时 early return 原样返回，标签式引用随之进入
    后续轮上下文——这正是 multi 第 2 轮 JSON 破坏的来源。
    """

    def test_strips_refs_even_when_pii_off(self, monkeypatch):
        from app.api import chat

        monkeypatch.setattr(chat, "cfg", lambda: _Cfg(mask_pii=False))
        history = [
            {"role": "assistant", "content": '甲应当继续履行<ref id="《民法典》#第577条"/>合同。'},
        ]
        out = chat._mask_history(history)
        assert out[0]["content"] == "甲应当继续履行合同。"

    def test_pii_on_still_masks_after_strip(self, monkeypatch):
        from app.api import chat

        monkeypatch.setattr(chat, "cfg", lambda: _Cfg(mask_pii=True))
        content = '甲应当继续履行<ref id="《民法典》#第577条"/>合同，电话13812345678。'
        out = chat._mask_history([{"role": "assistant", "content": content}])
        c = out[0]["content"]
        assert "<ref" not in c
        assert "13812345678" not in c
        assert "[手机号]" in c
        assert "甲应当继续履行合同" in c

    def test_user_message_also_stripped_pii_off(self, monkeypatch):
        # 剥离对整条 history 生效，不区分角色：user 转述里同样可能带标签
        from app.api import chat

        monkeypatch.setattr(chat, "cfg", lambda: _Cfg(mask_pii=False))
        out = chat._mask_history([{"role": "user", "content": '参见<ref id="《民法典》#第577条"/>这条'}])
        assert out[0]["content"] == "参见这条"
