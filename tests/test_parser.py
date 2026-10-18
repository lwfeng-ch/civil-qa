from pathlib import Path

import pytest

from app.corpus.parser import parse_dir, validate

RAW = Path(__file__).resolve().parent.parent / "data" / "raw" / "minfadian"


@pytest.fixture(scope="module")
def articles():
    return parse_dir(RAW, "中华人民共和国民法典", "民法典", "2021-01-01")


def test_total_is_1260(articles):
    assert len(articles) == 1260


def test_numbering_is_contiguous(articles):
    stats = validate(articles, 1260)
    assert stats.missing == []
    assert stats.duplicated == []
    assert stats.first_no == 1
    assert stats.last_no == 1260


def test_no_empty_article(articles):
    assert all(a.text.strip() for a in articles)


def test_article_577_content(articles):
    art = next(a for a in articles if a.article_no == 577)
    assert "违约责任" in art.text
    assert art.chapter.startswith("第八章")
    assert art.part == "合同编"


def test_hierarchy_context(articles):
    art = next(a for a in articles if a.article_no == 1)
    assert art.part == "总则"
    assert "基本规定" in art.chapter


def test_last_article(articles):
    art = next(a for a in articles if a.article_no == 1260)
    assert "2021年1月1日" in art.text


def test_empty_heading_does_not_break_context(articles):
    # 附则文件里存在孤立的「##」，不应把 part 覆盖成 "#"
    art = next(a for a in articles if a.article_no == 1260)
    assert art.part == "附则"


def test_id_format(articles):
    assert articles[0].id == "《民法典》#第1条"
