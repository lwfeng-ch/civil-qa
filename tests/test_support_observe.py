# -*- coding: utf-8 -*-
"""P-6 阶段一守卫：支撑判据的 observe-only 通道（默认关）。

为什么单独成文件（2026-12-13 实施）：
原代码只有「`CIVIL_QA_SUPPORT_GATE` 一开就门控」一种形态——`verdict.py` 直接把
`status` 置 `retry` 并打回，**没有留痕分支**，观测层也没有 support 入口
（`grep support app/observe/ app/loop/trace.py` = 0）。而执行计划要求
「先留痕、标定误报率后再决定是否门控」（历史判别力 precision 0.80 / recall 0.06，
T06/T34/T46/T47 一个都没抓到）。本文件钉住新通道的三件事：

1. 两个开关都关时：`checks`/`status`/`answer` 与改动前**逐位相同**；
2. 只开 observe：判定结果写进 `checks`（`support:observed`）但 **status 不变**；
3. 只开 gate：维持历史语义（打回 `support_gate`）；
4. 两者同开：**observe 优先**，不改 status。
"""
from __future__ import annotations

from app.config import VerifyConfig
from app.corpus.parser import Article
from app.verify.support import OBSERVE_ENV, SWITCH_ENV, observe_only_on
from app.verify.verdict import Verifier

#: 一条与论断几乎不重合的条文正文（覆盖率必然低于阈值 0.10）。
ART_UNRELATED = "当事人订立合同，应当具有相应的民事权利能力和民事行为能力。"


def _art(no: int, text: str = ART_UNRELATED) -> Article:
    return Article(
        law="中华人民共和国民法典",
        law_abbr="民法典",
        article_no=no,
        article_no_cn=str(no),
        text=text,
    )


class _Stub:
    def __init__(self, arts):
        self.by_no = {a.article_no: a for a in arts}
        self.by_id = {a.id: a for a in arts}

    def exists(self, law_abbr: str, no: int) -> bool:
        a = self.by_no.get(no)
        return a is not None and a.law_abbr == law_abbr

    def get(self, article_id: str):
        return self.by_id.get(article_id)

    def law_of_no(self, no: int):
        return "民法典"

    def owner_of(self, no: int):
        return "民法典"


#: 论断与被引正文二元组几乎不重合 → 覆盖率远低于 0.10 → 应被判无支撑。
#:
#: ⚠️ `<ref/>` 必须紧贴论断末尾、**不能隔着句号**（实测结论）：
#: `chain.split_claims()` 先按句读切分再挂 citation，句号后的 ref 会落到下一个
#: 空片段上，于是该论断变成 `citations=()` 而被跳过——那样测出来的「无 finding」
#: 是切分造成的，不是判据行为。
ANSWER_LOW_COVER = "定金罚则的适用前提是主合同有效且定金已实际交付<ref id=\"《民法典》#第1条\"/>"


def _run(monkeypatch):
    monkeypatch.delenv("CIVIL_QA_CHAIN_INHERIT", raising=False)
    retriever = _Stub([_art(1)])
    v = Verifier(retriever, VerifyConfig())
    return v.verify(
        ANSWER_LOW_COVER,
        evidence_ids={"《民法典》#第1条"},
        ever_searched=True,
        question="定金能不能退？",
    )


# ---------------------------------------------------------------- 开关语义


def test_observe_switch_off_by_default():
    assert observe_only_on({}) is False
    assert observe_only_on({OBSERVE_ENV: "0"}) is False
    assert observe_only_on({OBSERVE_ENV: "on"}) is True


# ---------------------------------------------------------------- 关闭态零行为


def test_both_off_is_bitwise_unchanged(monkeypatch):
    """两个开关都关：不得出现任何 support:* 诊断项，support_report 必须为空。"""
    monkeypatch.delenv(SWITCH_ENV, raising=False)
    monkeypatch.delenv(OBSERVE_ENV, raising=False)
    res = _run(monkeypatch)
    assert not any(c.startswith("support:") for c in res.checks)
    assert res.support_report == {}
    assert res.status == "pass"


# ---------------------------------------------------------------- 只留痕：不改 status


def test_observe_only_does_not_change_status(monkeypatch):
    """留痕模式下即使判出无支撑，也**不得**改 status（这是本轮的核心约束）。"""
    monkeypatch.delenv(SWITCH_ENV, raising=False)
    monkeypatch.setenv(OBSERVE_ENV, "1")
    res = _run(monkeypatch)

    assert res.status == "pass", "留痕模式不得打回"
    assert res.step != "support_gate"
    assert "support:observed" in res.checks, "应留下 observed 诊断项"
    assert "support:flagged" not in res.checks, "留痕模式不得写 flagged"
    assert res.support_report, "应写出 support_report 供标定"
    assert res.support_report["enforce"] is False


def test_observe_writes_findings_detail(monkeypatch):
    monkeypatch.delenv(SWITCH_ENV, raising=False)
    monkeypatch.setenv(OBSERVE_ENV, "1")
    res = _run(monkeypatch)
    rep = res.support_report
    assert rep["enabled"] is True
    assert rep["threshold"] == 0.10  # 默认阈值
    assert rep["claims_total"] >= 1
    assert any(c.startswith("support:") for c in res.checks)


# ---------------------------------------------------------------- 门控：历史语义不变


def test_gate_still_retries(monkeypatch):
    """`CIVIL_QA_SUPPORT_GATE=1` 下的历史语义必须原样保留（打回 support_gate）。"""
    monkeypatch.setenv(SWITCH_ENV, "1")
    monkeypatch.delenv(OBSERVE_ENV, raising=False)
    res = _run(monkeypatch)
    assert res.status == "retry"
    assert res.step == "support_gate"
    assert "support:flagged" in res.checks


def test_observe_wins_over_gate(monkeypatch):
    """两者同开：observe 优先，不改 status（更保守的一侧必须赢）。"""
    monkeypatch.setenv(SWITCH_ENV, "1")
    monkeypatch.setenv(OBSERVE_ENV, "1")
    res = _run(monkeypatch)
    assert res.status == "pass", "observe 优先时不得打回"
    assert "support:observed" in res.checks
    assert "support:flagged" not in res.checks
    assert res.support_report["enforce"] is False


# ---------------------------------------------------------------- 无 finding 时不打扰


def test_no_finding_writes_nothing(monkeypatch):
    """答案正常（无 finding）时，留痕也不该塞任何 support:* 诊断项。"""
    monkeypatch.delenv(SWITCH_ENV, raising=False)
    monkeypatch.setenv(OBSERVE_ENV, "1")

    art = _art(
        586,
        "当事人可以约定一方向对方给付定金作为债权的担保。定金的数额由当事人约定；"
        "但是，不得超过主合同标的额的百分之二十，超过部分不产生定金的效力。",
    )
    retriever = _Stub([art])
    v = Verifier(retriever, VerifyConfig())
    res = v.verify(
        "定金不得超过主合同标的额的百分之二十，超过部分不产生定金的效力。<ref id=\"《民法典》#第586条\"/>",
        evidence_ids={"《民法典》#第586条"},
        ever_searched=True,
        question="定金能超过20%吗？",
    )
    assert not any(c.startswith("support:observed") for c in res.checks)
