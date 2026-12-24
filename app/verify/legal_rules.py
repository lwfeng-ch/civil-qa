"""民法典候选规则目录。只接受本地声明，法源版本与法律审校分开管理。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache

from ..corpus.parser import Article
from ..loop.evidence import Evidence

LAW = "中华人民共和国民法典"
REVIEW = "待专业审校"
ACTIVE = "现行有效"


@dataclass(frozen=True)
class Fact:
    key: str
    yes: str
    no: str


@dataclass(frozen=True)
class Branch:
    claim: str
    require: tuple[str, ...]
    exclude: tuple[str, ...]
    positive: str
    negative: str


@dataclass(frozen=True)
class Rule:
    id: str
    version: str
    law: str
    article_no: int
    text: str
    topics: tuple[str, ...]
    purpose: str
    scope: str
    conditions: tuple[str, ...]
    exceptions: tuple[str, ...]
    review: str
    facts: tuple[Fact, ...] = ()
    branches: tuple[Branch, ...] = ()

    @property
    def source_id(self) -> str:
        return f"《民法典》#第{self.article_no}条"


def matches_source(rule: Rule, article: Article | Evidence | None) -> bool:
    """只忽略排版空白。缺状态、同号异法或残缺款均不构成支持。"""
    return bool(article is not None and not getattr(article, "_invalid_source", False)
                and article.id == rule.source_id and article.law == rule.law == LAW
                and article.article_no == rule.article_no and getattr(article, "status", None) == ACTIVE
                and isinstance(article.text, str) and "".join(article.text.split()) == "".join(rule.text.split()))


def _strings(values: tuple[str, ...]) -> bool:
    return isinstance(values, tuple) and all(isinstance(s, str) and s.strip() for s in values)


def _patterns(location: str, left: str, right: str) -> None:
    try:
        if not _strings((left, right)) or left == right or any(re.compile(p).search("") for p in (left, right)):
            raise ValueError(f"{location}：正反识别式相同、缺失或匹配空串")
    except re.error as exc:
        raise ValueError(f"{location}：无效识别式 {exc}") from exc


def validate_catalog(rules: tuple[Rule, ...]) -> None:
    """建索引之前拒绝重复、缺项、无效引用及可静态判定的相反分支。"""
    ids, sources = set(), set()
    for position, rule in enumerate(rules, 1):
        where = f"规则 {position} ({rule.id})"
        if (not _strings((rule.id, rule.version, rule.text, rule.purpose, rule.scope))
                or rule.law != LAW or type(rule.article_no) is not int or rule.article_no <= 0
                or rule.review != REVIEW or not isinstance(rule.facts, tuple) or not isinstance(rule.branches, tuple)
                or any(not fields or not _strings(fields) for fields in (rule.topics, rule.conditions, rule.exceptions))):
            raise ValueError(f"{where}：必填字段、法源或审校状态无效")
        if rule.id in ids or rule.source_id in sources:
            raise ValueError(f"{where}：重复 ID 或法源 {rule.source_id}")
        ids.add(rule.id)
        sources.add(rule.source_id)
        if rule not in _LEGACY and (not rule.facts or not rule.branches):
            raise ValueError(f"{where}：事实和判定分支须同时定义")
        keys = set()
        for fact in rule.facts:
            if not isinstance(fact, Fact) or not _strings((fact.key,)) or fact.key in keys:
                raise ValueError(f"{where}：事实键缺失或重复")
            keys.add(fact.key)
            _patterns(f"{where} 事实 {fact.key}", fact.yes, fact.no)
        seen = set()
        for branch in rule.branches:
            if (not isinstance(branch, Branch) or not _strings((branch.claim,))
                    or not _strings(branch.require) or not _strings(branch.exclude)):
                raise ValueError(f"{where}：分支格式无效")
            here = f"{where} 分支 {branch.claim}"
            require, exclude = frozenset(branch.require), frozenset(branch.exclude)
            if not (require or exclude) or (require | exclude) - keys or require & exclude:
                raise ValueError(f"{here}：条件为空、引用未知或相互矛盾")
            _patterns(here, branch.positive, branch.negative)
            signature = (require, exclude, frozenset((branch.positive, branch.negative)))
            if signature in seen:
                raise ValueError(f"{here}：同一条件下的重复或相反命题")
            seen.add(signature)


# 条文按本地现行版本完整固化。旧检查仍由 consultation_facts 的专用判断执行。
_LEGACY = (
    Rule(
        "civil-677", "1", LAW, 677,
        "借款人提前返还借款的，除当事人另有约定外，应当按照实际借款的期间计算利息。",
        ("提前还款", "提前清偿", "提前偿还", "提前返还", "提前还贷", "实际借款期间", "实际借款的期间"),
        "提前还款计息及另约例外", "提前返还借款的计息期间",
        ("已提前清偿借款", "未另约计息期间"), ("当事人另有约定",), REVIEW,
    ),
    Rule(
        "civil-718", "1", LAW, 718,
        "出租人知道或者应当知道承租人转租，但是在六个月内未提出异议的，视为出租人同意转租。",
        ("转租", "转房出租"), "转租同意推定及期间异议例外", "出租人对承租人转租的默示同意",
        ("出租人知悉转租", "知悉后已满六个月", "期间无异议"), ("期间提出异议",), REVIEW,
    ),
    Rule(
        "civil-726", "1", LAW, 726,
        "出租人出卖租赁房屋的，应当在出卖之前的合理期限内通知承租人，承租人享有以同等条件优先购买的权利；"
        "但是，房屋按份共有人行使优先购买权或者出租人将房屋出卖给近亲属的除外。\n\n"
        "出租人履行通知义务后，承租人在十五日内未明确表示购买的，视为承租人放弃优先购买权。",
        ("优先购买", "优先买房"), "承租人优先购买及按份共有人、近亲属例外与放弃", "租赁房屋出卖",
        ("出售承租房屋", "同等条件购买", "无按份共有人行权", "买方非出租人近亲属", "承租人未放弃"),
        ("按份共有人行权", "向近亲属出卖", "通知后十五日内未明确表示购买"), REVIEW,
    ),
    Rule(
        "civil-1217", "1", LAW, 1217,
        "非营运机动车发生交通事故造成无偿搭乘人损害，属于该机动车一方责任的，应当减轻其赔偿责任，"
        "但是机动车使用人有故意或者重大过失的除外。",
        ("好意同乘", "无偿搭乘", "免费搭乘", "好意搭乘"), "好意同乘减责及例外", "无偿搭乘人受损的减责范围",
        ("非营运机动车", "无偿搭乘人因交通事故受损", "机动车一方责任"), ("机动车使用人故意或重大过失",), REVIEW,
    ),
    Rule(
        "civil-1176", "1", LAW, 1176,
        "自愿参加具有一定风险的文体活动，因其他参加者的行为受到损害的，受害人不得请求其他参加者承担侵权责任；"
        "但是，其他参加者对损害的发生有故意或者重大过失的除外。\n\n"
        "活动组织者的责任适用本法第一千一百九十八条至第一千二百零一条的规定。",
        ("自甘风险", "文体活动", "其他参加者"), "自甘风险、参加者例外及组织者界限", "第一款其他参加者的侵权责任",
        ("自愿参加有一定风险的文体活动", "因其他参加者行为受损"), ("其他参加者故意或重大过失", "组织者责任另定"), REVIEW,
    ),
    Rule(
        "civil-184", "1", LAW, 184, "因自愿实施紧急救助行为造成受助人损害的，救助人不承担民事责任。",
        ("紧急救助", "救助人", "受助人"), "紧急救助的受损对象", "救助人对受助人的民事责任",
        ("自愿实施紧急救助", "造成受助人损害"), ("不覆盖第三人损害",), REVIEW,
    ),
)


@cache
def catalog(*, trial: bool) -> tuple[Rule, ...]:
    rules = _LEGACY
    if trial:
        from .legal_rule_trial import TRIAL_RULES

        rules += TRIAL_RULES
    validate_catalog(rules)
    return rules


def topics_in(text: str, *, trial: bool) -> list[Rule]:
    """每条只取最早一次出现，位置相同时沿用按条号排序。"""
    found = []
    for rule in catalog(trial=trial):
        positions = [text.index(word) for word in rule.topics if word in text]
        if positions:
            found.append((min(positions), rule.article_no, rule))
    return [rule for _, _, rule in sorted(found)]
