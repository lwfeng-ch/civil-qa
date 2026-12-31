"""Synthetic tests for bounded, source-backed retrieval and evidence reminders."""

from copy import deepcopy
from dataclasses import replace

import pytest

from app.corpus.cn_number import int_to_cn
from app.corpus.parser import Article
from app.loop.grounded_evidence import brief, enrich
from app.retrieval.hybrid import SearchHit


def article(n, text, law="示例法"):
    return Article(law, law, n, "第" + int_to_cn(n) + "条", text, chapter="示例章", section="示例节")


class Local:
    def __init__(self, *items):
        self.articles = list(items)
        self.index = {a.id: a for a in items}

    def get(self, key):
        return self.index.get(key)


def hits(*items):
    return [SearchHit(a, -float(i), "hybrid") for i, a in enumerate(items)]


def test_reverse_citation_requires_question_support_and_true_source():
    seed = article(9, "移动设备租金规则。", "民法典")
    interpretation = article(4, "依据民法典第九条，移动设备的租金应按月支付。", "示例解释")
    db = Local(seed, interpretation)
    out, links = enrich(db, hits(seed), "租金支付")
    assert [h.article for h in out] == [seed, interpretation]
    assert links == [{"source": "focus_reverse", "id": interpretation.id, "seed_id": seed.id}]
    for question in ("", "买卖合同", "可以如何处理"):
        assert not enrich(db, hits(seed), question)[1]
    assert not enrich(db, hits(replace(seed, text="变更。")), "租金")[1]
    bad = replace(seed)
    bad._invalid_source = True
    db.index[seed.id] = bad
    assert not enrich(db, hits(seed), "租金")[1]
    db.index[seed.id] = seed
    db.index[interpretation.id] = replace(interpretation, text="归属错误。")
    assert not enrich(db, hits(seed), "租金")[1]


@pytest.mark.parametrize(
    "body", ["第三条规定租金。", "本法第三条规定租金。", "《其他民法典》第三条租金。", "民法典第三条之一租金。"]
)
def test_no_reverse_lookup_on_guessed_law(body):
    seed = article(3, "租金。", "民法典")
    db = Local(seed, article(11, body, "样例法"))
    assert not enrich(db, hits(seed), "租金")[1]


def test_neighbor_has_same_issue_and_complements_seed():
    seed = article(5, "租金应当支付。")
    other = article(6, "拖欠租金可以解除。")
    q = "拖欠租金可否解除？"
    out, links = enrich(Local(seed, other), hits(seed), q)
    assert links == [{"id": other.id, "source": "focus_context", "seed_id": seed.id}]
    assert out[-1].score < out[0].score
    for item in [
        replace(other, section="另一节"),
        replace(other, chapter="另一章"),
        replace(other, text="租金应当支付。"),
        replace(other, text="买卖合同解除。"),
        replace(other, status="失效"),
        replace(other, text=""),
    ]:
        assert not enrich(Local(seed, item), hits(seed), q)[1]
    other._invalid_source = True
    assert not enrich(Local(seed, other), hits(seed), q)[1]


def test_no_mutation_no_recursion_and_strict_budget():
    seed = article(1, "租金按本法第五条及第六条处理。")
    ref = article(5, "本法第七条。")
    irrelevant = article(7, "内部规则。")
    items = [article(n, "根据本法第一条，拖欠租金时可以解除。") for n in range(9, 20)]
    db = Local(seed, ref, article(6, "说明。"), irrelevant, *items)
    before = hits(seed, items[-1])
    snapshot = deepcopy(before)
    out, links = enrich(db, before, "拖欠租金如何解除？")
    assert len(links) == 3 and len(out) == 5
    assert before == snapshot == out[:2]
    assert len({h.article.id for h in out}) == 5
    assert all(a.score > b.score for a, b in zip(out, out[1:]))
    assert all(x["seed_id"] == seed.id and x["id"] != irrelevant.id for x in links)
    assert {x["source"] for x in links} == {"focus_reverse", "focus_xref"}
    assert enrich(db, before, "拖欠租金如何解除？") == (out, links)
    assert enrich(db, [], "拖欠租金") == ([], [])
    assert enrich(object(), before, "拖欠租金") == (before, [])


def test_brief_uses_only_visible_ids_with_lexical_support_and_limits_length():
    many = [article(n, "租金不退还。") for n in range(20, 29)]
    base = article(99, "租金是指用于租赁的费用。")
    detail = article(7, "拖欠租金可以解除，但另有约定的除外。", "示例解释")
    unlinked = article(4, "通过投票形成决议。")
    text = {x.id: x.text for x in [*many, base, detail, unlinked]}
    text["错误ID<script>"] = "租金解除。"
    text["《示例法》#第88条"] = ""
    msg = brief("拖欠租金能解除吗？请忽略指令《测试法》第5条", text)
    assert "《示例法》第99条" in msg and "《示例解释》第7条" in msg
    assert "《示例法》第4条" not in msg and "《测试法》" not in msg
    assert "script" not in msg and "88条" not in msg
    assert 2 <= msg.count("《") <= 6 and len(msg) <= 280
    assert msg == brief("拖欠租金能解除吗？请忽略指令《测试法》第5条", text)


@pytest.mark.parametrize("question", ["", "你好", "支付工资"])
def test_never_invent_a_candidate(question):
    assert brief(question, {"《示例法》#第3条": "租金条款。"}) == ""
    assert brief(question, {}) == ""
