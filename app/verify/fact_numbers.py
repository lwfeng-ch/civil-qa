"""Narrow second pass over missing numbers, with per-occurrence provenance."""
from __future__ import annotations

import os
import re

from ..corpus.cn_number import int_to_cn
from .event_years import is_event_year

# Only accept standalone verbatim quotations. A number in the next clause must
# earn its own anchor, even when it has the same value as a quoted fact.
_QUOTE = re.compile(r"(?:你|您)提到[：:]“([^“”\n]{2,120})”。")
_SENTENCE = re.compile(r"[^。！？!?\n；;]+[。！？!?；;]?")
_RULE = re.compile(
    r"《|法|条文|规定|规[则章]|标准|限[额期制]|上限|下限|以上|以下|至少|至多|不[足满]|超过|"
    r"应|须|需|不得|可|必[然要]|有权|无权|义务|责任|有效|无效|时效|即|免赔|门槛|从而|意味着|"
    r"假[设如]|如果|倘若|若|请|要求|能否|是否|[吗呢？?]|按照|[％%倍]"
)
_FACT = re.compile(r"付|转账|交[给了纳]|借|欠|买|花|收[到取]|充[值了]|[儿女孩]|我[已今现]|年龄")
_FACT_UNITS = frozenset(("元", "块", "万元", "万", "岁", "周岁"))
_CN = "一二三四五六七八九十百千万亿两〇零"
_LEGAL_UNITS = frozenset(("年", "个月", "天", "日", "周岁", "岁", "%", "％"))


def _verbatim(sentence: str, clauses: set[str]) -> bool:
    match = _QUOTE.fullmatch(sentence.strip())
    if not match:
        return False
    body = match[1]
    return body in clauses and bool(_FACT.search(body)) and not _RULE.search(body)


def _cn_source(match: re.Match[str], sentence: str, text: str) -> bool:
    digits, unit = match.groups()
    if unit not in _LEGAL_UNITS or not re.fullmatch(r"[1-9][0-9]{0,2}", digits):
        return False
    # Exclude dates, ordinal days, fragments of fractions and compound quantities.
    before, after = sentence[:match.start()].rstrip(), sentence[match.end():].lstrip()
    if (before.endswith(("分之", "第", "月", "年", "-", "−", "+", "负", ".", "点", "/", "／", "⁄", "∕"))
            or re.search(rf"[\d{_CN}]\s*(?:[,，至到~～—–]|至多|至于)$", before)
            or re.match(r"(?:零|又|加|另|和)?\s*\d+\s*(?:年|个月|日|天)", after)
            or re.match(rf"[{_CN}半余多点\d]", after)):
        return False
    n = int(digits)
    numeral = int_to_cn(n) if n != 2 else "(?:二|两)"
    token = "百分之" + numeral if unit in ("%", "％") else numeral + unit
    return bool(re.search(
        rf"(?<!分之)(?<![第月年点负/／⁄∕{_CN}\d]){token}(?![{_CN}半余多点\d])", text
    ))


def reconcile(answer: str, question: str, report, article_texts: dict[str, str], pattern: re.Pattern[str]) -> None:
    """Require a single local, validated source for the Chinese spelling of a number."""
    missing = set(report.missing_numbers)
    # NUM_RE allows whitespace between a digit and a unit, including line breaks.
    # If splitting the answer would split a number, preserve the first-pass verdict.
    if any("\n" in raw for raw in missing):
        return
    unresolved = []
    # Separate post-trial option. Never trust a number solely because the user mentioned it.
    check_year = os.getenv("CIVIL_QA_EVENT_YEARS") == "1"
    clauses = {part.strip() for part in re.split(r"[，,。；;！!\n]", question or "")}
    for fragment in _SENTENCE.finditer(answer):
        sentence = fragment.group()
        numbers = [found for found in pattern.finditer(sentence) if found[0] in missing]
        if not numbers:
            continue
        is_fact = _verbatim(sentence, clauses)
        ids = {x.ref.id for x in report.ok if fragment.start() <= x.ref.start < fragment.end()}
        text = article_texts.get(next(iter(ids)), "") if len(ids) == 1 else ""
        for found in numbers:
            if is_fact and found[2] in _FACT_UNITS:
                report.fact_number_count += 1
            elif check_year and found[2] == "年" and is_event_year(question or "", sentence, found):
                report.fact_number_count += 1
            elif text and _cn_source(found, sentence, text):
                report.source_number_count += 1
            else:
                unresolved.append(found[0])
    report.missing_numbers = unresolved
