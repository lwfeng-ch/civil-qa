# -*- coding: utf-8 -*-
"""塌缩程序化兜底（P1-1）的离线测试。"""
import pytest

from app.loop.collapse_rescue import insert_refs, switch_on, MIN_ANSWER_CHARS


EVIDENCE = [
    ("《民法典》#第577条", "当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、采取补救措施或者赔偿损失等违约责任。"),
    ("《民法典》#第186条", "因当事人一方的违约行为，损害对方人身权益、财产权益的，受损害方有权选择请求其承担违约责任或者侵权责任。"),
]


class TestInsertRefs:
    def test_no_ref_answer_gets_ref(self):
        answer = "房东不退押金，你可以主张违约责任。对方不履行合同义务，应当赔偿损失。"
        new_answer, inserted = insert_refs(answer, EVIDENCE)
        assert inserted == ["《民法典》#第577条"]
        assert '<ref id="《民法典》#第577条"/>' in new_answer
        # 论证文本不得被改写
        assert "房东不退押金" in new_answer

    def test_low_relevance_sentence_not_forced(self):
        answer = "今天天气不错，适合出门散步。"
        new_answer, inserted = insert_refs(answer, EVIDENCE)
        assert inserted == []
        assert new_answer == answer

    def test_already_cited_sentence_skipped(self):
        answer = '可以主张违约责任<ref id="《民法典》#第577条"/>。'
        new_answer, inserted = insert_refs(answer, EVIDENCE)
        assert inserted == []
        assert new_answer.count("<ref") == 1

    def test_max_inserts_capped(self):
        answer = "。".join(["对方不履行合同义务应当赔偿损失"] * 10) + "。"
        new_answer, inserted = insert_refs(answer, EVIDENCE, max_inserts=3)
        assert len(inserted) <= 3


class TestSwitch:
    def test_default_off(self):
        assert switch_on(env={}) is False

    def test_env_on(self):
        assert switch_on(env={"CIVIL_QA_COLLAPSE_RESCUE": "1"}) is True

    def test_min_answer_chars_threshold(self):
        assert MIN_ANSWER_CHARS >= 150


# ---------------- engine 接线回归（P1-1，默认关=逐位不变） ----------------
#
# 复现形态（取证：P1 交付总结 §五，A14/T09）：先检索一次，之后每轮**逐字重交**
# 同一段 ≥150 字零引用答案 —— 正是长塌缩的机器复现。验收/锚定各环节全部走
# 真实 Verifier，只有检索层换成固定返回第 577 条的假 retriever（离线可控）。

from types import SimpleNamespace

from app.config import load_config
from app.corpus.parser import Article
from app.loop.engine import Engine
from app.loop.protocol import Decision

TEXT_577 = (
    "当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、"
    "采取补救措施或者赔偿损失等违约责任。"
)
ART_577 = Article(
    law="中华人民共和国民法典",
    law_abbr="民法典",
    article_no=577,
    article_no_cn="五百七十七",
    text=TEXT_577,
)

#: 与 577 条高相关的零引用长答案（无任何 <ref 或《…》第N条写法、无阿拉伯数值，
#: 避免 number_anchor 误伤）：论证完整，只缺引用 —— 塌缩兜底的目标形态。
LONG_COLLAPSE_ANSWER = (
    "房东不退押金属于不履行合同义务的情形。当事人一方不履行合同义务或者履行"
    "合同义务不符合约定的，应当承担违约责任。你可以主张继续履行、采取补救措施"
    "或者赔偿损失。具体而言，先书面催告对方返还押金并保留凭证；协商不成的，可以"
    "向人民法院起诉，请求判令对方返还押金并赔偿因迟延履行造成的损失。主张违约"
    "责任时应当保留租赁合同、支付凭证与交接记录，这些是证明合同关系与履行情况"
    "的依据。综上，押金应当返还，拒不返还的须承担违约责任。"
)


class _SingleArticleRetriever:
    """固定返回第 577 条的假检索器：search 供证据池装配，get/exists 供锚定核验。"""

    health: dict = {}

    def search(self, q, top_k, intent=None, use_domain_prior=False, question=None):
        return [SimpleNamespace(article=ART_577, score=1.0, source="test")]

    def get(self, cid):
        return ART_577 if cid == ART_577.id else None

    def exists(self, law, no):
        return no == 577 and "民法典" in (law or "")


class _LongCollapseDriver:
    """T09 长塌缩的脚本化复现：第 1 轮检索，之后永远逐字重交同一份零引用长答案。"""

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.turn = 0

    def decide(self, messages, runtime):
        self.turn += 1
        if self.turn == 1:
            return Decision(
                tool="submit_plan", args={"queries": ["合同违约 赔偿损失"]}, raw="plan"
            )
        return Decision(
            tool="submit_answer", args={"answer": self.answer}, raw="answer"
        )


def _run_engine(tmp_path):
    c = load_config()
    c.loop.wall_time_s = 30
    eng = Engine(
        c,
        retriever=_SingleArticleRetriever(),
        driver=_LongCollapseDriver(LONG_COLLAPSE_ANSWER),
    )
    # 事件断言用进程内回调而不是读 trace 文件：后者是跨运行追加的共享文件
    # （logs/ 下按 source 聚合），此前运行留下的记录会污染「事件不在」类断言。
    events: list[dict] = []
    res = eng.run(
        "房东不退押金怎么办？",
        trace_dir=str(tmp_path),
        trace_source="test",
        on_event=events.append,
    )
    return res, events


def test_switch_off_keeps_original_path(tmp_path, monkeypatch):
    """开关关：走原路径 give_up（retry_exhausted），无 collapse_rescue 事件。"""
    monkeypatch.delenv("CIVIL_QA_COLLAPSE_RESCUE", raising=False)
    res, events = _run_engine(tmp_path)
    assert all(e.get("event") != "collapse_rescue" for e in events)
    # 原路径行为不变：no_citation 反复打回，最终重试耗尽 give_up
    assert res.status == "give_up"
    assert "retry_exhausted" in res.checks


def test_switch_on_rescues_long_collapse(tmp_path, monkeypatch):
    """开关开：byte-identical 重交的第 2 次起由程序补挂引用，重验后 pass。"""
    monkeypatch.setenv("CIVIL_QA_COLLAPSE_RESCUE", "1")
    res, events = _run_engine(tmp_path)
    assert any(e.get("event") == "collapse_rescue" for e in events)
    assert res.status == "passed"
    assert "《民法典》#第577条" in [c.article_id for c in res.citations]
    # 论证文本未被改写（保界切分 + 句末插入）
    assert "房东不退押金" in res.answer
    assert '<ref id="《民法典》#第577条"/>' in res.answer
