"""在一轮检索后补充少量可核实的条文，仅返回原列表之外的候选。"""
from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from math import nextafter

from ..corpus.cn_number import ARTICLE_TOKEN_RE, article_id, int_to_cn, parse_article_no
from ..corpus.parser import Article
from ..retrieval.bm25 import expand_query, tokenize
from ..retrieval.hybrid import Retriever, SearchHit
from ..verify.legal_rules import ACTIVE

_SELF = re.compile(r"(本法|本解释|本规定)\s*$")
# “民法典”也可能是其他法名的一部分，只解析完整书名或有明确边界的法名。
_CODE = re.compile(
    r"(?:《(?:中华人民共和国)?民法典》|中华人民共和国民法典|"
    r"(?:^|[\s，。；：]|依据|依照|适用|认定为|符合|参照|按照|根据|违反|属于|基于)民法典)\s*$"
)
_PREVIOUS = re.compile(r"前条(?:第[一二三四五六七八九十\d]+[款项])?(?:的)?规定")
_GENERIC = {"可以", "应当", "如何", "规定", "依法", "根据", "按照", "或者", "民法典", "当事人", "人民法院"}


def _references(seed: Article) -> Iterator[tuple[str, int]]:
    # 仅在连续列举条号时继承法名，不将孤立条号或外法条号指向同号的本法。
    law = ""
    end = 0
    for match in ARTICLE_TOKEN_RE.finditer(seed.text):
        before = seed.text[end:match.start()]
        end = match.end()
        if own := _SELF.search(before):
            kind = own.group(1)[1:]
            title = seed.law_abbr
            actual = "解释" if "解释" in title else "规定" if "规定" in title else "法" if "法" in title else ""
            law = title if kind == actual else ""
        elif _CODE.search(before):
            law = "民法典"
        elif before.strip() not in {"、", "和", "及", "或者", "以及"}:
            law = ""
        token = match.group(1)
        if law and "万" not in token and len(token) <= 10 and not re.match(r"\s*之[一二三四五六七八九十\d]", seed.text[end:]):
            no = parse_article_no(token)
            if 0 < no < 10000 and token in (str(no), int_to_cn(no)):
                yield law, no


def _valid(art: Article | None) -> bool:
    return (isinstance(art, Article) and art.status == ACTIVE and not getattr(art, "_invalid_source", False)
            and bool(art.text.strip() and art.law and art.law_abbr) and art.article_no > 0)


def _same_section(a: Article, b: Article | None) -> bool:
    return bool(b and a.chapter and a.law == b.law and a.context_label() == b.context_label())


def expand_evidence(
    retriever: Retriever, hits: Sequence[SearchHit], question: str, limit: int = 2,
) -> list[SearchHit]:
    """用检索器已有的本地 ID 映射补一跳。原命中、分数、顺序均不改写。"""
    get = getattr(retriever, "get", None)
    if not hits or limit <= 0 or not callable(get):
        return []
    seen = {hit.article.id for hit in hits}
    seeds: dict[str, Article] = {}
    for hit in hits[:4]:
        original = get(hit.article.id)
        if _valid(original) and _valid(hit.article) and original == hit.article:
            seeds[original.id] = original
    if not seeds:
        return []
    terms = {w for w in tokenize(expand_query(question), bigram=False) if len(w) > 1} - _GENERIC
    candidates: dict[str, tuple[tuple[int, int, int], SearchHit]] = {}
    score = min(hit.score for hit in hits)

    for rank, seed in enumerate(seeds.values()):
        law = seed.law_abbr
        links = dict.fromkeys(_references(seed), "focus_xref")
        for delta in (-1, 1):
            links.setdefault((law, seed.article_no + delta), "focus_neighbor")
        for (abbr, no), source in links.items():
            key = article_id(abbr, no)
            if key in seen or no <= 0:
                continue
            art = get(key)
            if not _valid(art) or art.id != key:
                continue
            if abbr == law and art.law != seed.law:
                continue
            if abbr != law and art.law not in ("民法典", "中华人民共和国民法典"):
                continue
            overlap = sum(w in art.text for w in terms)
            direct = source == "focus_xref"
            if not direct:
                # 同章同节仅表示位置相邻，另需前条依赖，或两侧均命中且案情词吻合。
                if not _same_section(seed, art):
                    continue
                prior = no < seed.article_no and _PREVIOUS.search(seed.text)
                following = no > seed.article_no and _PREVIOUS.search(art.text)
                between = _same_section(art, seeds.get(article_id(law, 2 * no - seed.article_no)))
                if not prior and not (overlap and (following or between)):
                    continue
            priority = (int(direct), overlap, -rank)
            if key not in candidates or priority > candidates[key][0]:
                candidates[key] = (priority, SearchHit(art, 0, source, {"seed_id": seed.id}))

    ordered = sorted(candidates.values(), key=lambda pair: pair[0], reverse=True)
    extras = []
    for _, hit in ordered[:min(limit, 2)]:
        # 即使分数微小或为负，补充条文也不得挤掉原始命中。
        score = nextafter(score, float("-inf"))
        hit.score = score
        extras.append(hit)
    return extras
