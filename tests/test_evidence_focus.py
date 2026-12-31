"""不依赖题集、外部服务或共享索引，用虚构条文验证补充证据的界限。"""
from copy import deepcopy
from dataclasses import replace

import pytest

from app.corpus.cn_number import int_to_cn
from app.corpus.parser import Article
from app.loop.evidence_focus import expand_evidence
from app.retrieval.hybrid import SearchHit


def art(n, text, abbr="示例法", **kw):
    return Article(abbr, abbr, n, "第" + int_to_cn(n) + "条", text, chapter="示例章", **kw)


class Local:
    def __init__(self, *articles):
        self.items = {a.id: a for a in articles}

    def get(self, key):
        return self.items.get(key)


def hits(*articles):
    return [SearchHit(a, 1 / (i + 1), "hybrid") for i, a in enumerate(articles)]


def test_explicit_links_are_unique_bounded_and_not_recursive():
    seed = art(4, "本法第一条、第二条及本法第3条的规定适用。")
    one = art(1, "本法第六条的规定适用。")
    two = art(2, "租金约定应明确。")
    db = Local(seed, one, two, art(3, "其他内容。"), art(6, "不得递归。"))
    original = hits(seed)
    snapshot = deepcopy(original)
    out = expand_evidence(db, original, "租金如何约定？", limit=9)
    assert len(out) == 2 and two.id in {h.article.id for h in out}
    assert len({h.article.id for h in out}) == 2
    assert all(h.source == "focus_xref" and h.score < original[-1].score for h in out)
    assert all(h.features["seed_id"] == seed.id for h in out)
    assert original == snapshot
    assert not expand_evidence(db, original, "租金", limit=0)
    assert len(expand_evidence(db, original, "租金", limit=1)) == 1
    assert not expand_evidence(db, hits(*db.items.values()), "租金")


def test_law_and_article_must_be_unambiguous():
    seed = art(6, "民法典第三条及本解释第四条。", "示例解释")
    target = art(3, "民事规则。", "民法典")
    fourth = art(4, "解释规则。", "示例解释")
    db = Local(seed, target, fourth, art(3, "错误。", "示例解释"))
    out = expand_evidence(db, hits(seed), "如何适用？")
    assert {h.article.id for h in out} == {target.id, fourth.id}


@pytest.mark.parametrize("text", [
    "另法第三条。", "第三条。", "本法第三条之一。", "本法第六条。",
    "《其他民法典》第三条。", "其他民法典第三条。", "本法第二三条。", "本法第万万条。",
    "本解释第三条。", "本规定第三条。",
])
def test_does_not_infer_other_laws_or_subarticles(text):
    seed = art(6, text)
    db = Local(seed, art(3, "不应补充。"), art(3, "不应补充。", "民法典"))
    assert not expand_evidence(db, hits(seed), "本法第三条")


def test_interpretation_does_not_treat_text_of_other_law_as_self():
    seed = art(6, "适用本法第三条。", "示例法解释")
    assert not expand_evidence(Local(seed, art(3, "其他规则。", "示例法解释")), hits(seed), "规则")


def test_contextual_neighbor_must_be_in_same_section_and_relevant():
    seed = art(6, "担保人可以追偿。")
    following = art(7, "前条规定的担保人，应当说明追偿事由。")
    assert expand_evidence(Local(seed, following), hits(seed), "担保人如何追偿？")[0].source == "focus_neighbor"
    assert not expand_evidence(Local(seed, following), hits(seed), "房屋租赁")
    assert not expand_evidence(Local(seed, replace(following, section="异节")), hits(seed), "担保人追偿")
    assert not expand_evidence(Local(seed, replace(following, chapter="异章")), hits(seed), "担保人追偿")
    assert not expand_evidence(Local(seed, art(7, "担保人追偿。")), hits(seed), "担保人追偿")


def test_prior_clause_dependency_and_two_independent_seeds():
    first = art(5, "担保合同应当书面约定。")
    middle = art(6, "担保合同的追偿规则。")
    last = art(7, "担保合同到期。")
    db = Local(first, middle, last)
    assert not expand_evidence(db, hits(first, first), "担保合同追偿")
    assert expand_evidence(db, hits(first, last), "担保合同追偿")[0].article == middle
    other = replace(last, chapter="下一章")
    assert not expand_evidence(Local(first, middle, other), hits(first, other), "担保合同追偿")
    prev = replace(last, text="前条规定情形除外。")
    assert expand_evidence(Local(prev, middle), hits(prev), "还可以吗？")[0].article == middle


def test_no_unverified_or_unavailable_material():
    seed = art(1, "依据本法第八条。")
    target = art(8, "担保合同。")
    db = Local(seed, target)
    assert expand_evidence(db, hits(seed), "担保合同")[0].article == target
    assert not expand_evidence(object(), hits(seed), "担保合同")
    assert not expand_evidence(db, [], "担保合同")
    assert not expand_evidence(db, hits(replace(seed, text="伪造本法第八条。")), "担保合同")
    for bad in (replace(target, text=""), replace(target, status="已废止"), replace(target, law="另一部法律")):
        assert not expand_evidence(Local(seed, bad), hits(seed), "担保合同")
    target._invalid_source = True
    assert not expand_evidence(db, hits(seed), "担保合同")
