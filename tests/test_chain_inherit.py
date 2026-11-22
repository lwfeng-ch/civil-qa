# -*- coding: utf-8 -*-
"""结论句继承紧邻论断的依据：默认关；开后只认一步、不级联、不伪造引用。

实测依据（2026-11-16，T46 三次串行复测，v10 + 四开关 + JSON_MODE，
prompt_fingerprint=8eae43e2 / 4179 字符）：修好「沉默打回」与「反向指令交替」之后
仍在 5 轮内 give_up，run1/run3 的 verify 序列连续四次
``['refs:5','chain:repair']`` / ``['refs:6','chain:repair']`` —— 引用 5–6 条、
从未超限，卡点只剩「核心结论句自身不带 <ref/>」这一条**写作结构**。

反事实：删掉 ``_support()`` 里的继承分支，本文件前两条立刻变红；
去掉 ``failure_kind()`` 里 chain/structure 的登记，最后一条变红。
"""
from __future__ import annotations

from app.judge import failure_kind
from app.verify import chain as ch

AID = "《民法典》#第282条"
CITED = f'《民法典》第282条规定，共有部分产生的收入属于业主共有<ref id="{AID}"/>。'
CONCLUSION = "因此，物业应当返还电梯广告收入。"


def _emap():
    return {AID: ch.ExistenceCheck(AID, status=ch.EXIST_OK)}


def _run(answer, citations, monkeypatch):
    """跑 run_chain 但桩掉两层外部依赖：只验判定结构与 checks 留痕。"""
    monkeypatch.setattr(
        ch,
        "check_existence",
        lambda citations, retriever: [ch.ExistenceCheck(AID, status=ch.EXIST_OK)] if citations else [],
    )
    monkeypatch.setattr(ch, "check_applicability", lambda *a, **k: [])
    return ch.run_chain("电梯广告收入归谁", answer, citations, None, enabled=True)


def test_conclusion_inherits_adjacent_supported_claim(monkeypatch):
    """开时：结论句无自带引用，但紧邻论断已支撑 → 判 supported，且不伪造 citations。"""
    monkeypatch.setenv(ch.INHERIT_ENV, "1")
    got = ch._support(ch.split_claims(CITED + CONCLUSION), _emap())
    concl = [c for c in got if c.kind == "conclusion"]
    assert concl, "用例依赖 split_claims 切出结论句"
    assert concl[0].support_status == "supported"
    assert concl[0].citations == (), "不得把前一句的引用写进结论句：那会让逐句核验失真"


def test_inherit_off_keeps_previous_behavior(monkeypatch):
    """关时（默认）：结论句仍判 unsupported —— 历史跑批必须可复现。"""
    monkeypatch.delenv(ch.INHERIT_ENV, raising=False)
    got = ch._support(ch.split_claims(CITED + CONCLUSION), _emap())
    concl = [c for c in got if c.kind == "conclusion"][0]
    assert concl.support_status == "unsupported"


def test_no_inherit_from_unsupported_neighbour(monkeypatch):
    """前一条论断自己就没有引用时，结论句不得从它继承。"""
    monkeypatch.setenv(ch.INHERIT_ENV, "1")
    got = ch._support(ch.split_claims("合同应当继续履行。" + CONCLUSION), _emap())
    concl = [c for c in got if c.kind == "conclusion"][0]
    assert concl.support_status == "unsupported"


def test_no_cascade_beyond_one_step(monkeypatch):
    """不级联：第一条结论继承成功后，第二条结论不得再继承它。"""
    monkeypatch.setenv(ch.INHERIT_ENV, "1")
    answer = CITED + CONCLUSION + "故，物业还应当公示广告收入。"
    got = ch._support(ch.split_claims(answer), _emap())
    concl = [c for c in got if c.kind == "conclusion"]
    assert len(concl) == 2, f"用例依赖两句结论，实际 {len(concl)}"
    assert concl[0].support_status == "supported"
    assert concl[1].support_status == "unsupported", "继承不得级联，否则长尾全被放松"


def test_inherit_is_recorded_and_passes(monkeypatch):
    """开时整份判定 pass，并把继承次数记进 checks（可复核）。"""
    monkeypatch.setenv(ch.INHERIT_ENV, "1")
    rep = _run(CITED + CONCLUSION, [object()], monkeypatch)
    assert rep.verdict == ch.VERDICT_OK, rep.feedback
    assert "chain:ok" in rep.checks
    assert "chain:inherit:1" in rep.checks


def test_without_inherit_same_answer_is_repair(monkeypatch):
    """关时同一份答案仍被判 repair —— 这是反事实对照，证明开关真的在起作用。"""
    monkeypatch.delenv(ch.INHERIT_ENV, raising=False)
    rep = _run(CITED + CONCLUSION, [object()], monkeypatch)
    assert rep.verdict == ch.VERDICT_REPAIR
    assert not any(c.startswith("chain:inherit") for c in rep.checks)


def test_zero_citation_answer_never_inherits(monkeypatch):
    """整份答案零引用时，继承分支不可能成功（不得把「不检索不引用」放行）。"""
    monkeypatch.setenv(ch.INHERIT_ENV, "1")
    rep = _run(CONCLUSION, [], monkeypatch)
    assert rep.verdict == ch.VERDICT_REPAIR
    assert not any(c.startswith("chain:inherit") for c in rep.checks)


def test_failure_kind_treats_diagnostics_as_info():
    """chain:* / structure:* 是诊断项，不得被兜底成 gate（否则 passed 题被记成执行失败）。"""
    for text in ("chain:ok", "chain:repair", "chain:inherit:1", "structure:vague_conclusion"):
        assert failure_kind(text) == "info", text
    # 反向：真正的执行失败仍必须落在缺陷档。
    assert failure_kind("gate:protocol_failure") == "gate"
    assert failure_kind("retry_exhausted") == "model"
    assert failure_kind("refs:5") == "info"
