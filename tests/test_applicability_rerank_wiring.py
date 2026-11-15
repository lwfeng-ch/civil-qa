"""适用性重排信号接入检索管线（T-02.2）的守卫。

三条纪律各配断言，任一条失守都意味着「默认关」或「只重排不删」被打破：

1. 开关关：`apply_rerank` 返回**逐位等于输入**（列表相等，含顺序）；
2. 开关开：候选长度与集合不变，只可能换顺序 ——「信息不足」不得被当成「不适用」；
3. 接进 `Retriever._search` 后前缀一致性 `search(q,10) == search(q,30)[:10]` 仍成立。

第 3 条为什么必须有：`top_k` 决定哪些条文活成证据（`engine._search` 传
`top_k=cfg.retrieval.top_k`），若重排依赖 top_k，同一个 query 在不同 top_k 下会给出
不同前缀，R@k 立刻变成不可比的量。本项目历史上这条不成立过（26 题里 22 题前缀不一致），
代价是整批消融的差异全是伪差异。
"""
from __future__ import annotations

import pytest

from app.applicability import rerank
from app.applicability.schema import ApplicabilityLevel

#: 第1199条（无行为能力人）与第1201条（限制行为能力人）语义相邻、适用主体不同。
#: 这里只作**回归样本**，不构成对正式代码任何按题号的特判。
CANDIDATES = [
    (
        "《民法典》#第1201条",
        "无民事行为能力人或者限制民事行为能力人在幼儿园、学校或者其他教育机构学习、生活期间，"
        "受到幼儿园、学校以外的第三人人身损害的，由第三人承担侵权责任。",
    ),
    (
        "《民法典》#第1199条",
        "无民事行为能力人在幼儿园、学校或者其他教育机构学习、生活期间受到人身损害的，"
        "幼儿园、学校或者其他教育机构应当承担侵权责任。",
    ),
    (
        "《民法典》#第1188条",
        "无民事行为能力人、限制民事行为能力人造成他人损害的，由监护人承担侵权责任。",
    ),
]

QUESTION = "我女儿 5 岁，在舞蹈班摔倒受伤，同班小朋友去拉她导致，谁赔"


def test_switch_off_returns_input_verbatim(monkeypatch):
    """默认关的第一条硬要求：不产生任何行为差异（含顺序）。"""
    monkeypatch.delenv(rerank.SWITCH_ENV, raising=False)
    out = rerank.apply_rerank(QUESTION, CANDIDATES)
    assert out == list(CANDIDATES)


def test_switch_on_keeps_every_candidate(monkeypatch):
    """反事实：打开开关也不许删除候选。

    删除等于系统替模型做了一次它没做的排除；信息不足 ≠ 不适用。
    """
    monkeypatch.setenv(rerank.SWITCH_ENV, "1")
    out = rerank.apply_rerank(QUESTION, CANDIDATES)
    assert len(out) == len(CANDIDATES)
    assert sorted(out) == sorted(CANDIDATES)


def test_order_is_monotone_by_level(monkeypatch):
    """输出顺序必须与 ORDER 权重单调不减：只降权，不越权。"""
    monkeypatch.setenv(rerank.SWITCH_ENV, "1")
    key = rerank.rank_signal(rerank.evaluate_candidates(QUESTION, CANDIDATES))
    ids = [cid for cid, _ in rerank.apply_rerank(QUESTION, CANDIDATES)]
    weights = [key[i] for i in ids]
    assert weights == sorted(weights)


def test_insufficient_is_not_punished_like_not_applicable():
    """「信息不足」必须比「不适用」靠前，否则证据不足等于被判死。"""
    assert (
        rerank.ORDER[ApplicabilityLevel.INSUFFICIENT]
        < rerank.ORDER[ApplicabilityLevel.NOT_APPLICABLE]
    )
    assert (
        rerank.ORDER[ApplicabilityLevel.POSSIBLE]
        < rerank.ORDER[ApplicabilityLevel.INSUFFICIENT]
    )
    assert rerank.ORDER[ApplicabilityLevel.DIRECT] == min(rerank.ORDER.values())


@pytest.fixture(scope="module")
def retriever(index_ready):
    """真实索引上的检索器；无索引时由 `index_ready` skip（不是崩）。"""
    from app.config import load_config
    from app.retrieval.hybrid import Retriever

    return Retriever(load_config())


def test_question_param_is_inert_when_switch_off(retriever, monkeypatch):
    """接线本身不得改变行为：开关关时传 `question` 与不传必须逐位相同。"""
    monkeypatch.delenv(rerank.SWITCH_ENV, raising=False)
    base = [h.article.id for h in retriever.search(QUESTION, top_k=10)]
    with_q = [h.article.id for h in retriever.search(QUESTION, top_k=10, question=QUESTION)]
    assert with_q == base


def test_prefix_stable_with_switch_off(retriever, monkeypatch):
    monkeypatch.delenv(rerank.SWITCH_ENV, raising=False)
    a = [h.article.id for h in retriever.search(QUESTION, top_k=10, question=QUESTION)]
    b = [h.article.id for h in retriever.search(QUESTION, top_k=30, question=QUESTION)][:10]
    assert a == b


def test_prefix_stable_with_switch_on(retriever, monkeypatch):
    """本接线最容易踩的回归：重排若依赖 top_k，前缀立刻分裂。"""
    monkeypatch.setenv(rerank.SWITCH_ENV, "1")
    a = [h.article.id for h in retriever.search(QUESTION, top_k=10, question=QUESTION)]
    b = [h.article.id for h in retriever.search(QUESTION, top_k=30, question=QUESTION)][:10]
    assert a == b
