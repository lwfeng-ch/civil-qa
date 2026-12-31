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


def test_judicial_appendices_are_not_statute_text():
    from app.corpus.parser import STATUTE_SOURCES, parse_sources

    sources = [s for s in STATUTE_SOURCES if s.dir.startswith('data/raw/司法解释/')]
    items = parse_sources(sources, RAW.parents[2])
    assert len(items) == 466
    assert all(a.text.strip() and '> 来源' not in a.text for a in items)
    last = {a.law_abbr: a.text for a in items}
    assert last['建筑物区分所有权解释'] == '本解释自2009年10月1日起施行。'
    assert 'Notice:' not in last['城镇房屋租赁合同解释']
    assert last['合同编通则解释'].endswith('不适用本解释。')
    assert '本解释施行前已经终审' in last['合同编通则解释']
    assert last['侵权责任编解释一'].endswith('适用当时的法律、司法解释规定。')


def test_old_index_and_import_keep_substantive_paragraphs(tmp_path):
    from app.corpus.parser import Article, parse_file

    body = '本条含来源说明。\n\n第二段内容。'
    path = tmp_path / 'example.md'
    raw = body + '\n\n> 来源：https://example.org/doc'
    path.write_text('第一条 ' + raw, encoding='utf8')
    a, = parse_file(path, '测试法', '测试法')
    assert a.text == body
    assert Article.from_dict({**a.to_dict(), 'text': raw}).text == body
    assert Article.from_dict({**a.to_dict(), 'text': raw + '\n后续正文'}).text == raw + '\n后续正文'


def test_old_sqlite_footers_hidden_in_detail_and_search(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.api import admin, public
    from app.corpus import db
    from app.corpus.parser import Article

    cfg = SimpleNamespace(db_path=tmp_path / 'old.db')
    body = '第一段。\n\n过渡规定。'
    a = Article('测试法', '测试法', 1, '第一条', body + '\n\n> 来源：https://example.org/doc')
    db.build_db([a], cfg.db_path)
    monkeypatch.setattr(public, 'cfg', lambda: cfg)
    monkeypatch.setattr(admin, '_cfg', lambda: cfg)
    assert db.by_law(cfg.db_path, a.law_abbr)[0]['text'] == body
    row = public.get_article(a.id)
    assert row['text'] == body and row['char_len'] == len(body)
    assert db.stats(cfg.db_path)['longest'] == [{'id': a.id, 'char_len': len(body)}]
    assert admin.list_articles(q='example.org', page=1, size=20)['total'] == 0
    hit = admin.list_articles(q='过渡规定', page=1, size=20)['items'][0]
    assert hit['snippet'] == body.replace('\n', ' ') and hit['char_len'] == len(body)
