# -*- coding: utf-8 -*-
"""P1-1 引用数量：把「文档声称已实现」钉成「代码级事实」的守卫。

本文件由 `reports/_tmp/test_refs_budget_draft.py` 原样提升（2026-11-15 阶段 2）。

钉死四件事，每件都有可执行断言，不靠字段名猜：

  A. `checks` 里的 `refs:N` 是**信息项**：N = `len(report.checks)`，即本轮抽到的
     全部 RefCheck（含悬空、含编造），写入位置在**任何门控分支之前**。
     它与「是否被打回」无关——实测 A5/A6 里 `refs:3` / `refs:2` / `refs:5` 的行
     全部 `ok=True`、`execution_status=passed`。
  B. 真正的超限打回写的是 `too_many_refs:{len(over)}`，over = `report.ok` 里的引用
     原文（门控行 `if self.cfg.max_refs and len(report.ok) > self.cfg.max_refs:`）。两者是两个 check、两个量。
  C. `CIVIL_QA_REF_BUDGET` 未设时 `budget_from_env()` 返回 `None`：引擎完全不调用
     `refbudget`，答案字符串与改动前逐位相同。
  D. 默认 `max_total_refs=7` 在 `verify.max_refs=6` 下被 `clamp()` 夹成 **6**——
     即默认配置下并不存在「7 条预算」。

反事实（静态推理，未单独跑反事实批；理由见每则断言上方的机制说明）：
  - 把 `verdict.py:170` 的 `f"refs:{len(report.checks)}"` 改成 `f"ok:{len(report.ok)}"`，
    第 1、2 则断言会变红（它们要求「N 大于 ok 数」这一现象真实存在）。
  - 去掉 `refbudget.clamp()` 里对 `total` 的夹取，第 4 则断言会变红。
"""
from __future__ import annotations

from app.config import VerifyConfig
from app.corpus.parser import Article
from app.loop import refbudget
from app.verify.verdict import Verifier

NOS = (577, 586, 587, 588, 589, 590, 591)


def make_article(no: int) -> Article:
    return Article(
        law="中华人民共和国民法典",
        law_abbr="民法典",
        article_no=no,
        article_no_cn=str(no),
        text="……",
    )


class StubRetriever:
    """与 tests/test_verify.py 的桩同形：只实现 exists / get / by_no。

    `anchor._owner_law` / `anchor._article_by_no` 在缺 `law_of_no` /
    `article_by_no` 时退回 `by_no` 视图，行为与改动前等价，故本桩足以驱动整棵判定树。
    """

    def __init__(self, arts):
        self.by_no = {a.article_no: a for a in arts}
        self.by_id = {a.id: a for a in arts}

    def exists(self, law_abbr: str, no: int) -> bool:
        a = self.by_no.get(no)
        return a is not None and a.law_abbr == law_abbr

    def get(self, article_id: str):
        return self.by_id.get(article_id)


def _retriever() -> StubRetriever:
    return StubRetriever([make_article(n) for n in NOS])


def _tag(no: int) -> str:
    return f'<ref id="《民法典》#第{no}条"/>'


def _eid(no: int) -> str:
    return f"《民法典》#第{no}条"


# ---------------- A. refs:N 是信息项 ----------------


def test_refs_n_appears_on_a_passing_answer():
    """refs:3 与 status=pass 可以同时成立 -> refs:N 不是打回原因。

    `app/verify/verdict.py` 的 `refs:` 追加行（本轮加注释后位于 176 行）无条件 `res.checks.append(f"refs:{len(report.checks)}")`，
    位置在 `run_anchor` 之后、`if report.blocking` 之前，任何门控都没机会改写它。
    """
    v = Verifier(_retriever(), VerifyConfig(max_refs=6))
    ans = "结论一" + _tag(577) + "结论二" + _tag(586) + "结论三" + _tag(587)
    res = v.verify(ans, evidence_ids={_eid(n) for n in (577, 586, 587)}, ever_searched=True)
    assert res.status == "pass"
    assert "refs:3" in res.checks
    assert res.step == "pass"
    assert not any(c.startswith("too_many_refs") for c in res.checks)


def test_refs_n_counts_all_checks_while_gate_counts_only_ok():
    """refs:7 也能 pass：N 数的是全部 RefCheck（含悬空），门控数的是 report.ok。

    复刻 `reports/eval-2688-transport-2026-11-15.json` 的 T85：
    该行 `checks=['refs:7', 'dangling_stripped:1']`、**无** `too_many_refs`、`citations=4`。
    """
    v = Verifier(_retriever(), VerifyConfig(max_refs=6))
    ok_nos = (577, 586, 587, 588, 589, 590)  # 6 条在证据池内
    ans = "".join(f"结论{i}" + _tag(n) for i, n in enumerate(ok_nos)) + "另见" + _tag(591)
    res = v.verify(ans, evidence_ids={_eid(n) for n in ok_nos}, ever_searched=True)
    assert res.checks[0] == "refs:7"          # 6 ok + 1 悬空 = 7
    assert "dangling_stripped:1" in res.checks
    assert not any(c.startswith("too_many_refs") for c in res.checks)
    assert res.status == "pass"
    assert len(res.citations) == 6


# ---------------- B. 打回 check 的名字与量 ----------------


def test_the_real_rejection_uses_a_different_check_name():
    """超限打回写 `too_many_refs:N`（N = len(report.ok)），与 `refs:N` 是两个 check。

    故历史文档「too_many_refs 打回 32 次，分布 refs:7 18 次 / refs:8 9 次 …」
    属口径混用：`refs:N` 既不是打回结果，也不等于 `len(report.ok)`。
    """
    v = Verifier(_retriever(), VerifyConfig(max_refs=6))
    ans = "".join(f"结论{i}" + _tag(n) for i, n in enumerate(NOS))
    res = v.verify(ans, evidence_ids={_eid(n) for n in NOS}, ever_searched=True)
    assert res.status == "retry"
    assert res.step == "too_many_refs"
    assert "refs:7" in res.checks
    assert "too_many_refs:7" in res.checks
    assert res.feedback.count("必须删掉 1 条") == 1


# ---------------- C. 开关关 = 逐位不变 ----------------


def test_switch_off_returns_none_bitwise_unchanged():
    """未设 env 时必须返回 None；引擎据此完全不调用本模块。"""
    assert refbudget.budget_from_env(6, env={}) is None
    assert refbudget.budget_from_env(6, env={refbudget.SWITCH_ENV: "0"}) is None
    assert refbudget.switch_on({}) is False


# ---------------- D. clamp：默认 7 实际无效 ----------------


def test_default_total_7_is_actually_clamped_to_6():
    """默认 max_total_refs=7 在 verify.max_refs=6 下**实际等于 6**。"""
    assert refbudget.DEFAULT_MAX_TOTAL_REFS == 7   # 名义默认值仍是 7
    b = refbudget.budget_from_env(6, env={refbudget.SWITCH_ENV: "1"})
    assert (b.core, b.total) == (6, 6)             # 但被 clamp 成 6
    assert b.to_dict() == {"max_core_refs": 6, "max_total_refs": 6}


def test_clamp_does_not_bite_when_verify_is_unlimited():
    """verify.max_refs=0 表示不限，此时 7 才真的生效。"""
    b = refbudget.budget_from_env(0, env={refbudget.SWITCH_ENV: "1"})
    assert (b.core, b.total) == (6, 7)


def test_core_is_never_greater_than_total():
    b = refbudget.budget_from_env(
        6, env={refbudget.SWITCH_ENV: "1", refbudget.CORE_ENV: "9", refbudget.TOTAL_ENV: "9"}
    )
    assert b.core <= b.total
    assert (b.core, b.total) == (6, 6)


# ---------------- E. 裁剪边界：只删 <ref/>，不动正文 ----------------


def test_trim_only_removes_ref_tags_and_keeps_prose():
    ans = "甲" + _tag(577) + "乙" + _tag(586) + "丙" + _tag(587)
    t = refbudget.trim_answer(ans, refbudget.CitationBudget(core=1, total=1))
    assert t.changed is True
    for ch in ("甲", "乙", "丙"):
        assert ch in t.answer
    assert _tag(577) in t.answer
    assert _tag(586) not in t.answer and _tag(587) not in t.answer


def test_trim_dedupes_before_dropping():
    ans = _tag(577) * 3 + _tag(586)
    t = refbudget.trim_answer(ans, refbudget.CitationBudget(core=6, total=6))
    assert t.before == 2       # 去重前按 distinct 计
    assert t.deduped == 2
    assert t.answer.count("<ref") == 2
    assert t.dropped == ()


def test_text_form_refs_are_outside_the_trimmer_and_that_gap_is_real():
    """已知边界（**不是**待修 bug，是接口形状决定的上限）：

    `trim_answer` 只匹配 `<ref id="…"/>`；而 verdict 的 `extract_refs` 同样认
    「《民法典》第N条」这种正文写法（`protocol.py:215` 明确允许）。于是模型若把引用
    写成正文，refbudget 一点也裁不掉。要覆盖正文写法就必须删正文——那与「只删
    `<ref/>`、不动正文」的约束直接冲突，且会被 `app/verify/chain.py` 的 `_masking_risk` 判成
    「删引用掩盖结论」。故本模块的定位是「标签形态的减压阀」，不宣称能保证压到上限内。
    """
    b = refbudget.CitationBudget(core=1, total=1)
    ans = "《民法典》第577条规定；《民法典》第586条规定；第587条规定"
    assert refbudget.trim_answer(ans, b).changed is False

    v = Verifier(_retriever(), VerifyConfig(max_refs=6))
    prose = "；".join(f"《民法典》第{n}条规定" for n in NOS)
    res = v.verify(prose, evidence_ids={_eid(n) for n in NOS}, ever_searched=True)
    assert "refs:7" in res.checks
    assert res.step == "too_many_refs"


# ---------------- F. 展示上限 = 验收上限（P0-3） ----------------


def test_max_citations_aligned_with_max_refs():
    """max_citations 与 max_refs 同值：最终展示条数上限 = 验收打回上限（P0-3）。

    取证：verdict.py:291 用 `max_citations` 截断最终 citations 列表（前端展示的
    引用条数），而 `max_refs` 门控的是打回上限（数 report.ok）。8/6 不同源时，
    第 7 条引用能通过验收、却在展示层被静默丢弃——「过了验收却不给展示」。
    对齐为 6 后两处同源；config.yaml 与 app/config.py 默认值须同步改。

    注：refbudget 正文写法裁剪（E②）降级为 E4 观察项——其收益取证取自
    R-14 之前，R-14 后 too_many_refs 是否仍打转未复测（计划 Task 5 范围收缩说明）。
    """
    from app.config import load_config

    cfg = load_config()
    assert cfg.verify.max_citations == cfg.verify.max_refs
