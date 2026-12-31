"""Recognize direct restatements of a dated civil event, never an isolated year."""

from __future__ import annotations

import re

_YEAR = re.compile(r"(?:19|20)[0-9]{2}年")
_SENTENCE = re.compile(r"[。；;！!\n]")
_COMMA = re.compile(r"[，,]")
_PREFIX = re.compile(r"假如|如果|假使|倘|若|适用|法|规定|应[当该]|必须|不得|之后|以前|或|可能|疑问")
_DOUBT = re.compile(
    r"还是|或|也许|大约|可能|似乎|存疑|不知真假|不确定|不清楚|记不[清得]|记错|记反|说错|写错|"
    r"更正|纠正|假消息|假的|不属实|有误|弄错|算错|改口|撤回|并未|不对|错了|并非|不是"
)
_UNCERTAIN = re.compile(
    r"假[设定]|推[算定测断]|倒推|大概|约为|截至|截止|届满|"
    r"期限|时效|施行|生效|实施|法定|"
    r"并非|不是|否认|不实|虚构|尚未|未曾|没有(?!(?:签字|见证人|签名))|不确定|未发生|不成立|不存在|"
    r"除非|即使|设想|前提|例如|举例|比方|譬如|按此|往前|算|推回|反推|计划|准备|拟定"
)
_ACTOR = r"(?:我(?:的)?(?:父母|父亲|母亲)|我们|你们|双方|对方|遗嘱人|父母|父亲|母亲|我|你|您)"
_LEAD = re.compile(rf"(?P<left>{_ACTOR})?[于在]?(?P<year>(?:19|20)[0-9]{{2}}年)(?P<right>{_ACTOR})?")
_CONTEXT = re.compile(
    r"^(?:结论[：:]\s*)?(?:关于|对于|需核实|需要核实|请核实|本案中?|[你您](?:提到|描述)的)?(?:这份|该)?"
)
# Qualifiers may be omitted but must never be added or swapped.
_EVENTS = {
    "will": r"(?:(?:以(打印|自书|代书)方式)?(?:订立|立下?|书立)(?:了|的|过)?(?:一份)?"
    r"(?:(打印|自书|代书|录音|公证|口头)的?)?|的?(打印|自书|代书|录音|公证|口头))遗嘱",
    "contract": r"(?:签约|(?:签订?|签署|订立)(?:了|的|过)?(?:一份)?(买卖|租赁|借款|劳动|购房)?合同"
    r"|的?(买卖|租赁|借款|劳动|购房)合同)",
    "buy_house": r"(?:买|购买|购)[了的]?(?:一套)?(?:房屋|房子|房)",
    "sell_house": r"(?:卖|出售)[了的]?(?:一套)?(?:房屋|房子|房)",
    "buy_car": r"(?:买|购买|购)[了的]?(?:一辆)?(?:汽车|车)",
    "sell_car": r"(?:卖|出售)[了的]?(?:一辆)?(?:汽车|车)",
    "borrow": r"(?:借入|借款|借了)",
    "lend": r"(?:出借|借给对方)",
    "marry": r"(?:登记结婚|(?:办理了?)?结婚登记|结婚)",
    "divorce": r"(?:登记离婚|(?:办理了?)?离婚登记|离婚)",
    "register": r"(?:办理了?)?(?P<kind>房屋|不动产|车辆)登记",
}
_PATTERNS = {label: re.compile(expr) for label, expr in _EVENTS.items()}
_AMOUNT = re.compile(r"了?(?:款项|钱|[0-9]+万?元)")
_ALIASES = {"你": "我", "您": "我", "你们": "我们"}


def _parse(clause: str, answer: bool):
    """Parse the entire clause, including its subject. No arbitrary gap before the verb."""
    if answer:
        clause = _CONTEXT.sub("", clause, count=1)
    lead = _LEAD.match(clause)
    if not lead or (lead["left"] and lead["right"]):
        return None
    who = lead["left"] or lead["right"] or ""
    if who.startswith("我" if answer else ("你", "您")):
        return None
    if who.startswith("我") and who.endswith(("父母", "父亲", "母亲")):
        who = who.removeprefix("我").removeprefix("的")
    who = _ALIASES.get(who, who)
    action = clause[lead.end() :]
    for label, pattern in _PATTERNS.items():
        event = pattern.match(action)
        if not event:
            continue
        rest = action[event.end() :]
        amount = not answer and label in ("borrow", "lend") and _AMOUNT.fullmatch(rest)
        check = answer and rest.startswith("时是否") and not re.search(r"\d|年", rest)
        if rest and not (amount or check):
            continue
        qualifiers = [x for x in event.groups() if x]
        if label in ("marry", "divorce") and "登记" in action:
            qualifiers.append("登记")
        if len(qualifiers) > 1:
            return None
        return label, who, next(iter(qualifiers), "")
    return None


def _matches(given, stated) -> bool:
    event, who, kind = stated
    return bool(
        given
        and given[0] == event
        and (not kind or kind == given[2])
        and (not who or who == given[1] or (event == "will" and who == "遗嘱人"))
    )


def is_event_year(question: str, sentence: str, match: re.Match[str]) -> bool:
    """Check a single occurrence against an explicit event in the current question."""
    year = match[0]
    if not _YEAR.fullmatch(year) or question.count(year) != 1 or sentence.count(year) != 1:
        return False
    if _DOUBT.search(question) or _DOUBT.search(sentence):
        return False
    if _UNCERTAIN.search(sentence) or _PREFIX.search(sentence[: match.start()]):
        return False
    start = max(sentence.rfind(c, 0, match.start()) for c in "，,") + 1
    clause = _COMMA.split(sentence[start:], 1)[0].strip().rstrip("。；;！!")
    stated = _parse(clause, True)
    if not stated:
        return False
    # An omitted subject may be inherited from the preceding clause.
    if not stated[1] and start and re.search(_ACTOR, sentence[:start]):
        return False
    for part in _SENTENCE.split(question):
        if part.count(year) != 1 or _UNCERTAIN.search(part) or _PREFIX.search(part.partition(year)[0]):
            continue
        for source in _COMMA.split(part):
            if year in source and _matches(_parse(source.strip(), False), stated):
                return True
    return False
