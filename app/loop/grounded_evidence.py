"""Local evidence follow-up and a bounded shortlist for the model's own review."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from math import nextafter

from ..corpus.cn_number import article_id
from ..corpus.parser import Article
from ..retrieval.bm25 import LEGAL_TERMS, expand_query, tokenize
from ..retrieval.hybrid import Retriever, SearchHit
from .evidence_focus import _GENERIC, _references, _same_section, _valid, expand_evidence

_ID = re.compile(r"《[\u4e00-\u9fff]{2,20}》#第[1-9][0-9]{0,3}条")
_COMMON = _GENERIC | {
    "是否",
    "可能",
    "能否",
    "可否",
    "处理",
    "需要",
    "条件",
    "情形",
    "法律",
    "责任",
    "承担",
    "行为",
    "要求",
    "合同",
    "主张",
    "双方",
    "对方",
    "关系",
    "有效",
    "情况",
    "其他",
    "有关",
    "什么",
    "现在",
    "问题",
    "依据",
    "约定",
    "权利",
    "义务",
    "相关",
    "知道",
    "没有",
    "执行",
    "提出",
    "以及",
    "适用",
    "进行",
    "人民法院",
}
_ROLES = (
    ("适用范围", re.compile("是指|本[法规定解释]+所称|适用于|包括下列")),
    ("例外", re.compile("除外|但是|不适用|另有规定|另有约定|不得对抗|特殊情况")),
    ("后果", re.compile("赔偿|返还|承担|无效|撤销|不予支持|解除|终止|丧失")),
    ("条件", re.compile("有下列|符合下列|应当具备|必须具备|下列条件")),
)


def _terms(question: str) -> set[str]:
    expanded = expand_query(question)
    raw = {w for w in tokenize(expanded, bigram=False) if re.fullmatch(r"[\u4e00-\u9fff]{2,12}", w)}
    # Keep exact legal terms even if the segmenter joins them with a preceding verb.
    return (raw | {term for term in LEGAL_TERMS if term in expanded}) - _COMMON


def _role(text: str) -> str:
    return next((role for role, rule in _ROLES if rule.search(text)), "规则")


def _overlap(terms: set[str], text: str) -> set[str]:
    return {w for w in terms if w in text}


def _related(articles: Sequence[Article], seeds: dict[str, Article], terms: set[str], seen: set[str]):
    """Look up links in the opposite direction, or nearby clauses on the same issue."""
    for art in articles:
        if not _valid(art) or art.id in seen:
            continue
        matches = _overlap(terms, art.text)
        if not matches:
            continue
        reverse = {article_id(law, no) for law, no in _references(art)} if "条" in art.text else set()
        for rank, seed in enumerate(seeds.values()):
            if art.law_abbr == seed.law_abbr and art.law != seed.law:
                continue
            if seed.id in reverse:
                # Only a valid Civil Code target can resolve a cross-law citation.
                if art.law_abbr != seed.law_abbr and seed.law not in {"民法典", "中华人民共和国民法典"}:
                    continue
                source = "focus_reverse"
            elif (
                abs(art.article_no - seed.article_no) <= 2
                and art.law_abbr == seed.law_abbr
                and _same_section(seed, art)
            ):
                shared = _overlap(matches, seed.text)
                if not shared or not matches - shared:
                    continue
                source = "focus_context"
            else:
                continue
            priority = (int(source == "focus_reverse"), len(matches), -rank)
            yield priority, art, source, seed.id


def enrich(retriever: Retriever, hits: Sequence[SearchHit], question: str) -> tuple[list[SearchHit], list[dict]]:
    """Preserve every original hit and score. Only original leaders can seed an extra."""
    out = list(hits)
    extras = expand_evidence(retriever, hits, question)
    seen = {h.article.id for h in [*hits, *extras]}
    articles = getattr(retriever, "articles", ())
    get = getattr(retriever, "get", None)
    if hits and callable(get) and isinstance(articles, Sequence) and articles:
        seeds = {}
        for hit in hits[:4]:
            original = get(hit.article.id)
            if _valid(original) and _valid(hit.article) and original == hit.article:
                seeds[hit.article.id] = hit.article
        terms = _terms(question)
        if seeds and terms:
            score = min(h.score for h in [*hits, *extras])
            candidates = _related(articles, seeds, terms, seen)
            for _, art, source, seed_id in sorted(candidates, key=lambda row: row[0], reverse=True):
                original = get(art.id)
                if art.id in seen or original != art or not _valid(original):
                    continue
                seen.add(art.id)
                score = nextafter(score, float("-inf"))
                extras.append(SearchHit(art, score, source, {"seed_id": seed_id}))
                if len(extras) >= 3:
                    break
    links = [{"id": h.article.id, "source": h.source, "seed_id": h.features["seed_id"]} for h in extras]
    return out + extras, links


def shortlist(question: str, texts: dict[str, str], *, ranked: bool) -> list[str]:
    """Return visible IDs only. The lexical selector sets both arms' per-block budget."""
    if not texts or not question:
        return []
    terms = _terms(question)
    candidates = []
    visible = []
    for key, text in texts.items():
        if not _ID.fullmatch(key) or not text:
            continue
        visible.append(key)
        matched = _overlap(terms, text)
        if matched:
            origin = "解释" if "解释" in key or "规定" in key else "法条"
            candidates.append((key, matched, origin, _role(text)))
    selected: list[str] = []
    covered: set[str] = set()
    kinds: set[str] = set()
    roles: set[str] = set()
    while candidates and len(selected) < 6:
        # Keep stable retrieval order on ties. Repeated keywords alone cannot fill the list.
        best = max(candidates, key=lambda x: (len(x[1] - covered), x[2] not in kinds, x[3] not in roles, len(x[1])))
        key, matched, origin, role = best
        if not (matched - covered) and origin in kinds and role in roles:
            break
        candidates.remove(best)
        covered.update(matched)
        kinds.add(origin)
        roles.add(role)
        selected.append(key)
    return visible[:len(selected)] if ranked else selected


def brief(question: str, texts: dict[str, str]) -> str:
    """Shortlist complementary visible rules without inserting them in the answer."""
    from . import grounded

    ranked = os.getenv("CIVIL_QA_RANKED_BRIEF") == "1" and grounded.enabled()
    ids = shortlist(question, texts, ranked=ranked)
    selected = [key.replace("#", "") + "（" + _role(texts[key]) + "）" for key in ids]
    if not selected:
        return ""
    return "逐项核对候选依据的适用条件，关注基础规则和例外。按争点选用，勿照抄清单。\n" + "、".join(selected)
