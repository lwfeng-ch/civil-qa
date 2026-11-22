# -*- coding: utf-8 -*-
"""结论句判定与依据继承：`故` 不得吃复合词；继承必须是双向一步。

回归背景（2026-11-16，用 T46 真实答案回放取证，不调模型）：
按 session 关联从 `logs/eval/traces.eval.jsonl` 取回三组会话 × 各 4 轮真实
`submit_answer` 答案，逐句跑 `split_claims / core_claim / _support`：

1. `CONCLUSION_MARKERS` 里的 `故` 是子串匹配，于是「故意或重大过失」「事故发生
   时」「无故」都被标成 `conclusion`（尾部 4000 行轨迹里分别出现 108 / 34 / 33 次），
   而 `core_claim()` 取第一条 conclusion —— 核心句随时会被一句「事故…」劫持。
2. 核心句在 T46 的每一轮里都是 `idx=0`（`prev=null`），`next` 为
   `["claim","supported",1]`；而旧继承只允许「从紧邻**上一条**继承」，
   结构上永远命中不了核心句 → `chain:repair` 每轮复现 → `retry_exhausted`。

反事实：把 `is_conclusion_sentence` 换回 `any(m in s for m in CONCLUSION_MARKERS)`，
第一条变红；把继承改回只读 `i-1`，第三条变红。
"""
from __future__ import annotations

from app.verify import chain as ch

AID = "《民法典》#第1188条"
CITED = f'依据：无民事行为能力人造成他人损害的，由监护人承担侵权责任《民法典》第1188条<ref id="{AID}"/>。'
HEAD_CONCLUSION = "结论：受伤女儿的赔偿责任主要由拉拽小朋友的监护人承担。"
TAIL_CONCLUSION = "因此，物业应当返还电梯广告收入。"


def _emap():
    return {AID: ch.ExistenceCheck(AID, status=ch.EXIST_OK)}


def test_compound_words_are_not_conclusions():
    """「故意 / 事故 / 无故」不得被判成收束句 —— 子串匹配的真实缺陷。"""
    for text in (
        "排除《民法典》第1176条的免责情形，需确定拉拽行为是否属于故意或重大过失。",
        "事故发生时未出生的胎儿，在出生后享有被扶养人生活费的请求权。",
        "若拉拽行为无故意或重大过失，受害人不得请求其他参加者承担侵权责任。",
        "该损害与设备故障无关。",
    ):
        assert ch.is_conclusion_sentence(text) is False, text


def test_real_conclusion_markers_still_recognized():
    """真正的收束语仍必须认出来，包括句首的「故」。"""
    for text in (
        HEAD_CONCLUSION,
        TAIL_CONCLUSION,
        "故，物业还应当公示广告收入。",
        "综上，学校应当承担相应的补充责任。",
        "可见该抵押行为对共同财产不产生效力。",
        "总之，监护人承担主要赔偿责任。",
    ):
        assert ch.is_conclusion_sentence(text) is True, text


def test_core_conclusion_at_head_inherits_from_next():
    """核心句在首位（prev=None）时，必须能从紧邻的下一条 supported 论断继承。"""
    ans = HEAD_CONCLUSION + CITED
    got = ch._support(ch.split_claims(ans), _emap(), inherit=True)
    concl = [c for c in got if c.kind == "conclusion"]
    assert len(concl) == 1, got
    core = ch.core_claim(got)
    assert core is not None and core.kind == "conclusion"
    assert core.support_status == "supported", "核心句在首位时仍拿不到依据 → 每轮都会判 chain:repair"
    assert core.citations == (), "不得把后一句的引用写进结论句：那会让逐句核验失真"


def test_inherit_off_keeps_unsupported():
    """关闭继承（默认）时，核心句仍判 unsupported —— 历史跑批必须可复现。"""
    got = ch._support(ch.split_claims(HEAD_CONCLUSION + CITED), _emap(), inherit=False)
    core = ch.core_claim(got)
    assert core.support_status == "unsupported"


def test_no_cascade_in_either_direction():
    """不级联：继承结果不得成为别人的依据。

    用例构造的坑（第一版写反了，红的是用例不是实现）：必须让「第二条结论句」的
    紧邻论断只有**继承来的**那条结论。第一版把 CITED 放在两条结论之间，于是第二条
    结论紧邻一条带引用的已支撑论断 —— 它合法地继承了 CITED，那是双向继承的正常
    行为，不是级联。这里把 CITED 放到最前，第二条结论的紧邻只剩「靠继承才 supported」
    的那条结论，它就必须仍判 unsupported。
    """
    ans = CITED + HEAD_CONCLUSION + "故，物业还应当公示广告收入。"
    got = ch._support(ch.split_claims(ans), _emap(), inherit=True)
    concl = [c for c in got if c.kind == "conclusion"]
    assert len(concl) == 2, got
    assert concl[0].support_status == "supported", "首条结论应从前一条带引用论断继承"
    assert concl[1].support_status == "unsupported", "继承不得级联，否则长尾全被放松"


def test_zero_citation_answer_never_inherits():
    """整份答案零引用时双向继承都不可能成功。"""
    ans = HEAD_CONCLUSION + "舞蹈班若未尽到管理职责，应承担相应的补充责任。"
    got = ch._support(ch.split_claims(ans), _emap(), inherit=True)
    assert all(c.support_status != "supported" for c in got) or not any(c.citations for c in got)
    core = ch.core_claim(got)
    assert core.support_status == "unsupported"
