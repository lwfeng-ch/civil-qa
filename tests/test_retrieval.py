import pytest

from app.config import load_config
from app.retrieval.hybrid import Retriever
from app.retrieval.understanding import analyze


@pytest.fixture(scope="module")
def retriever():
    cfg = load_config()
    if not cfg.index_path.exists():
        pytest.skip("索引未构建")
    return Retriever(cfg)


def test_domain_routing_contract():
    it = analyze("房东不退押金怎么办？")
    assert it.top_domain == "合同编"
    assert it.confidence > 0


def test_domain_routing_marriage():
    it = analyze("离婚时房子怎么分割？")
    assert it.top_domain == "婚姻家庭编"


def test_domain_routing_tort():
    it = analyze("楼上高空抛物砸伤人要赔吗？")
    assert it.top_domain == "侵权责任编"


def test_domain_multi_label():
    # 跨编问题必须保留多个先验，不能只留一个
    it = analyze("离婚后对方不配合办理房屋过户怎么办")
    names = [d for d, _ in it.domains]
    assert "婚姻家庭编" in names


def test_explicit_article_detected():
    it = analyze("民法典第五百七十七条怎么理解")
    assert 577 in it.explicit_articles


def test_no_domain_for_smalltalk():
    it = analyze("你是谁？")
    assert it.domains == []
    assert it.confidence == 0.0


def test_prior_is_bounded(retriever):
    it = analyze("房东不退押金怎么办？")
    hits = retriever.search("房东不退押金怎么办？", intent=it)
    assert hits
    for h in hits:
        p = h.features.get("prior", 1.0)
        assert 0.84 <= p <= 1.36


def test_explicit_article_ranked_first(retriever):
    it = analyze("民法典第五百七十七条")
    hits = retriever.search("民法典第五百七十七条", intent=it)
    assert hits[0].article.id == "《民法典》#第577条"
    assert hits[0].source == "article_no"


def test_diagnose_shape(retriever):
    d = retriever.diagnose("定金和订金有什么区别？")
    assert d["intent"]["top_domain"] == "合同编"
    assert d["hits"] and {"rank", "id", "score", "source", "part", "chapter"} <= set(d["hits"][0])
