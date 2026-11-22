# -*- coding: utf-8 -*-
"""引用数量门控按「不同法条」计数：同一法条重复写法不得算作多条。

回归背景（2026-11-16，A9/A10 单题串行探针，v10 + 四开关 + JSON_MODE，
prompt_fingerprint=8eae43e2 / 4179 字符）：
    A9 rerun2 两次 `refs:7 + too_many_refs:7`
    A10 run3  `refs:10 + too_many_refs:9`，此后连续两轮**稳定卡在 9 条**
             → 最终 answer_repeated（不是 A→B→A 交替，`_arbitrate()` 不触发）
关键：`CIVIL_QA_REF_BUDGET=1` 在这批探针里一直开着却仍超限 —— `refbudget` 只删
`<ref id="…"/>` 标签，管不到正文写法「《民法典》第577条」。

根因：`anchor.run_anchor()` 对 `extract_refs()` 抽到的每条写法逐条 append 进
`report.ok`，不去重；而 `extract_refs()` 同时识别严格式与标签式。于是同一法条
「正文写一次 + 标签打一次」计 2 条，提示词说的「最多引 6 条」（6 条不同法条）
与门控数的「写法出现次数」不是同一个量。

反事实：把 `verdict.py` 里那三行保序去重删掉，本文件第一条立刻变红。
"""
from __future__ import annotations

from app.config import VerifyConfig
from app.verify.verdict import Verifier


class _FakeArticle:
    def __init__(self, aid: str) -> None:
        law, no = aid.split("#")
        self.id = aid
        self.law = law.strip("《》")
        self.law_abbr = self.law
        self.article_no = int(no.strip("第条"))
        self.article_no_cn = no.strip("第条")
        self.text = f"{no} 本条为测试条文。"

    def context_label(self) -> str:
        return f"《{self.law}》"


class _FakeRetriever:
    def __init__(self, ids) -> None:
        self._arts = {i: _FakeArticle(i) for i in ids}

    def get(self, aid: str):
        return self._arts.get(aid)

    def exists(self, law: str, no: int) -> bool:
        return any(a.law == law and a.article_no == no for a in self._arts.values())

    def search(self, *a, **k):  # pragma: no cover - 本文件不检索
        return []


def _tag(n: int, law: str = "《民法典》") -> str:
    return f'<ref id="{law}#第{n}条"/>'


NOS = (577, 586, 587, 588, 589, 590, 591)


def _verifier(max_refs: int) -> Verifier:
    return Verifier(_FakeRetriever([f"《民法典》#第{n}条" for n in NOS]), VerifyConfig(max_refs=max_refs))


def test_same_article_repeated_writings_count_once():
    """同一法条「正文写法 + 标签写法」重复出现，只算 1 条 → 不得打回。

    这正是 A10 run3 的形态：模型把同一法条在多句里各写一次，计数虚高到 9 条，
    于是无论怎么删标签都降不下来。
    """
    v = _verifier(max_refs=6)
    body = "《民法典》第577条"
    ans = (
        f"依据{body}规定，违约方应当承担赔偿责任{_tag(577)}。\n"
        f"再次强调{body}的适用{_tag(577)}{_tag(577)}。"
    )
    res = v.verify(ans, evidence_ids={"《民法典》#第577条"}, ever_searched=True)
    assert res.status == "pass", res.checks
    assert not any(c.startswith("too_many_refs") for c in res.checks)


def test_seven_distinct_articles_still_rejected():
    """7 条**不同**法条仍必须打回：去重不得放过真正的罗列式引用。"""
    v = _verifier(max_refs=6)
    ans = "".join(f"结论{i}" + _tag(n) for i, n in enumerate(NOS))
    res = v.verify(ans, evidence_ids={f"《民法典》#第{n}条" for n in NOS}, ever_searched=True)
    assert res.status == "retry"
    assert res.step == "too_many_refs"
    assert "too_many_refs:7" in res.checks, res.checks
    assert res.feedback.count("必须删掉 1 条") == 1


def test_deduped_count_and_excess_message_agree():
    """去重后 N 与文案里的 excess 必须自洽（N - max_refs == 必须删掉的条数）。"""
    v = _verifier(max_refs=6)
    ans = "".join(f"结论{i}" + _tag(n) for i, n in enumerate(NOS))
    res = v.verify(ans, evidence_ids={f"《民法典》#第{n}条" for n in NOS}, ever_searched=True)
    n = int(res.checks[-1].split(":", 1)[1])
    assert n - 6 == 1
    assert res.feedback.count("必须删掉 1 条") == 1


def test_refs_marker_still_counts_all_writings():
    """`refs:N` 仍是信息项：记录全部写法条数，与门控量不是同一个数。"""
    v = _verifier(max_refs=6)
    ans = "《民法典》第577条" + _tag(577) + _tag(577)
    res = v.verify(ans, evidence_ids={"《民法典》#第577条"}, ever_searched=True)
    assert res.checks[0] == "refs:3", res.checks
    assert res.status == "pass"


def test_dedup_does_not_skip_anchor_errors():
    """去重只管计数：编造条号仍必须走 blocking 打回，不得被去重掩盖。"""
    v = _verifier(max_refs=6)
    ans = "依据《民法典》第9999条规定" + _tag(9999) + "，可以主张相应权利。"
    res = v.verify(ans, evidence_ids={"《民法典》#第577条"}, ever_searched=True)
    assert res.status == "retry"
    assert "anchor_blocking" in res.checks, res.checks
