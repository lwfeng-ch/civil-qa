import pytest

from app.corpus.cn_number import (
    article_id,
    cn_to_int,
    int_to_cn,
    normalize_article_text,
    parse_article_no,
)


@pytest.mark.parametrize(
    "cn,expected",
    [
        ("一", 1),
        ("十", 10),
        ("十一", 11),
        ("二十", 20),
        ("一百", 100),
        ("一百零一", 101),
        ("一百一十", 110),
        ("五百七十七", 577),
        ("一千", 1000),
        ("一千零一十", 1010),
        ("一千二百六十", 1260),
        ("二千零二十四", 2024),
    ],
)
def test_cn_to_int(cn, expected):
    assert cn_to_int(cn) == expected


def test_cn_to_int_digits():
    assert cn_to_int("577") == 577


def test_cn_to_int_invalid():
    with pytest.raises(ValueError):
        cn_to_int("第")
    with pytest.raises(ValueError):
        cn_to_int("")


@pytest.mark.parametrize("n", list(range(1, 1261)))
def test_roundtrip(n):
    assert cn_to_int(int_to_cn(n)) == n


@pytest.mark.parametrize(
    "text,expected",
    [
        ("第577条", 577),
        ("第五百七十七条", 577),
        ("第 577 条", 577),
        ("根据《民法典》第一千二百六十条", 1260),
    ],
)
def test_parse_article_no(text, expected):
    assert parse_article_no(text) == expected


def test_normalize():
    assert normalize_article_text("依据第五百七十七条") == "依据第577条"
    assert normalize_article_text("第577条与第一千二百六十条") == "第577条与第1260条"


def test_article_id():
    assert article_id("民法典", 577) == "《民法典》#第577条"
