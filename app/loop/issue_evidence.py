"""Issue-local citation checks on the evidence actually presented for this turn."""
from __future__ import annotations

from dataclasses import dataclass
import os
import re
import unicodedata

from ..verify.anchor import extract_refs
from . import grounded
from .grounded_evidence import _ID, _terms

_ASK = re.compile(r"吗|呢|是否|能否|可否|如何|怎样|怎么|谁|哪|多久|多少|什么|能不能|有没有|可不可以")
_RULE = re.compile(r"应当|有权|可以|不得|无权|无效|不予|必须|负有|承担|享有|解除|视为|消灭|生效|不承担")
_RESERVED = re.compile(r"不能确定|无法|尚需|还需|证据不足|缺少|需核实|建议咨询|仅供参考|不构成法律意见")
_GENERIC = {"应当", "不得", "随时", "能不能", "在哪", "有权", "规定", "法律", "责任", "怎么", "如何", "可以"}
_NON_CJK = re.compile(r"[^\u4e00-\u9fff]")
_LABELS = {"unseen": "引文未出现在本次送入的证据中", "misbound": "判断与引文可能错配",
           "polarity": "判断中的许可或禁止与所引原句相反",
           "mixed_weak": "同句并引的这条依据缺少对应原句，请说明其独立用途或撤去该引文",
           "uncited": "具体规则疑似漏引", "unaddressed": "分问可能遗漏"}


class EvidenceBlock(str):
    """A local marker. JSON transports only the string, never the side metadata."""
    texts: dict[str, str]


@dataclass(frozen=True)
class Issue:
    ordinal: int
    terms: tuple[str, ...]
    candidates: tuple[str, ...]


def _grams(text: str, n: int) -> set[str]:
    return {text[i:i + n] for i in range(len(text) - n + 1)}


def _clean(text: str) -> str:
    return _NON_CJK.sub("", text)


def _names(keys) -> str:
    return "、".join(k.replace("#", "") for k in keys)


def mapping(question: str, texts: dict[str, str]) -> list[Issue]:
    """Use only the current question and source wording. No labels or draft answer."""
    parts = [s.strip() for s in re.split(r"[？?！!。；;\n]+|[，,](?=[^，,。]{0,12}(?:如何|是否|能否|怎么|谁|多久))",
                                        question[:3000]) if s.strip()]
    asks = [p for p in parts if _ASK.search(p)]
    targets = asks if len(asks) > 1 else [question[:1500]]
    result = []
    for ordinal, fragment in enumerate(targets[:5], 1):
        terms = sorted(t for t in _terms(fragment) - _GENERIC if t in fragment)
        freq = {t: sum(t in body for body in texts.values()) for t in terms}
        # A rare, explicit phrase is more useful here than repeated general vocabulary.
        grams = _grams(_clean(fragment), 4)
        scores = []
        for key, body in texts.items():
            found = [t for t in terms if t in body]
            if not found:
                continue
            shared = len(grams & _grams(_clean(body), 4))
            weight = sum(len(t) / freq[t] for t in found)
            scores.append((shared + weight, key, found))
        scores.sort(key=lambda item: -item[0])
        if scores:
            _, _, anchors = scores[0]
            anchors.sort(key=lambda t: (freq[t], -len(t), fragment.index(t)))
            result.append(Issue(ordinal, tuple(anchors[:4]), tuple(s[1] for s in scores[:2])))
    return result


def annotate(content: str, question: str, texts: dict[str, str]) -> str:
    guide = os.getenv("CIVIL_QA_ISSUE_GUIDE") == "1"
    check = os.getenv("CIVIL_QA_ISSUE_CHECK") == "1"
    if not (guide or check) or not grounded.enabled():
        return content
    offered = {k: s for k, s in texts.items() if _ID.fullmatch(k) and s.strip()}
    if guide:
        signals = mapping(question, offered)
        if signals:
            rows = [f"争点{i.ordinal}（{'、'.join(i.terms)}）可对照{_names(i.candidates)}。" for i in signals]
            content += (
                "\n［争点核对］逐问说明适用条件、例外和后果。以下按字面匹配，仅供核实。\n"
                + "\n".join(rows)
                + "\n请在每项具体规则旁写出直接支持它的完整法名和条号，逐项核对原文。"
                "也可选本次证据中的其他条文。依据不足要指出缺口，不要凑引文或输出清单。"
            )
    if not check:
        return content
    block = EvidenceBlock(content)
    block.texts = offered
    return block


def visible(messages) -> dict[str, str]:
    # A pasted <evidence> tag in a user prompt or an old answer is never a source.
    result: dict[str, str] = {}
    for message in messages:
        block = message.get("content")
        if message.get("role") == "user" and isinstance(block, EvidenceBlock):
            for key, body in block.texts.items():
                if len(body) > len(result.get(key, "")):
                    result[key] = body
    return result


def _clauses(answer: str, accepted: set[str]):
    previous: list[str] = []
    line_no = 0
    for line in re.split(r"([。！？!?；;\n]+)", answer):
        if re.fullmatch(r"[。！？!?；;\n]+", line):
            if "\n" in line:
                previous = []
            continue
        line_no += 1
        refs = extract_refs(line)
        local = list(dict.fromkeys(r.id for r in refs if r.id and r.id in accepted))
        for r in refs:
            line = line.replace(r.raw, " ")
        claim = _clean(line)
        if len(claim) >= 8 and _RULE.search(claim) and not _RESERVED.search(claim):
            yield line_no, line, local, previous
        previous = local


def _statements(answer: str, accepted: set[str]):
    for n, raw, local, previous in _clauses(answer, accepted):
        yield n, _clean(raw), local, previous


def _literal(value: str) -> str:
    # Numeric values, units and comparison signs must survive matching.
    normalized = unicodedata.normalize("NFKC", value)
    return re.sub(r"\s+", "", normalized).strip("《》「」‘’“”\"'(),、:")


def _without_attribution(line: str) -> str:
    return re.sub(r"^\s*(?:(?:依据|根据|依照|按照|依|据)(?=\s))?(?:\s*[、,，]|\s+[和与及](?=\s))*\s*", "", line)


def _literal_windows(text: str) -> set[str]:
    # Punctuation and numbers delimit phrases. A lookahead preserves overlapping windows.
    return set(re.findall(r"(?=([\u4e00-\u9fff]{4}))", text))


def mixed_findings(answer: str, texts: dict[str, str], accepted: set[str]) -> list[dict]:
    """Flag an unexplained co-citation only when a complete rule matches another cited source."""
    findings = []
    for n, raw, local, _ in _clauses(answer, accepted):
        if len(local) < 2 or any(not texts.get(key) for key in local):
            continue
        wording = _without_attribution(raw)
        rule = _literal(wording)
        if len(_clean(rule)) < 10:
            continue
        exact = [k for k in local if any(rule == _literal(s) for s in re.split(r"[。！？!?；;\n]", texts[k]))]
        if not exact:
            continue
        terms = _literal_windows(wording)
        if not terms:
            continue
        unsupported = [k for k in local if k not in exact and not terms & _literal_windows(texts[k])]
        if unsupported:
            findings.append(dict(reason="mixed_weak", clause=n, cited=unsupported, candidates=exact))
    return findings


def _local_findings(answer, texts, accepted):
    # Require a competing passage with an actual shared phrase. A low overlap
    # by itself says little about a valid paraphrase.
    sources = {k: _clean(body) for k, body in texts.items()}
    pairs = {k: _grams(body, 2) for k, body in sources.items()}
    phrases = {k: _grams(body, 6) for k, body in sources.items()}
    for line, raw, local, previous in _clauses(answer, accepted):
        claim = _clean(raw)
        tokens, spans = _grams(claim, 2), _grams(claim, 6)
        if not spans:
            continue
        plain = re.sub(r"^(?:依据|根据|依照|按照|依|据)", "", claim)
        if len(local) == 1 and len(plain) >= 10 and plain.count("不得") + plain.count("可以") == 1:
            quoted = _literal(_without_attribution(raw))
            opposite = quoted.replace("不得", "可以") if "不得" in quoted else quoted.replace("可以", "不得")
            original = texts.get(local[0], "")
            sentences = {_literal(s) for s in re.split(r"[。；;！？\n]", original) if s}
            if quoted not in sentences and opposite in sentences:
                yield dict(reason="polarity", clause=line, cited=local, candidates=local)
                continue
        strength = {k: len(tokens & v) / len(tokens) for k, v in pairs.items()}
        best_local = max((strength.get(k, 0) for k in local), default=0)
        if not local and any(spans & phrases.get(k, set()) and strength.get(k, 0) >= 0.53 for k in previous):
            continue
        exact_elsewhere = len(plain) >= 10 and any(plain in body for k, body in sources.items() if k not in local)
        if best_local >= 0.30 and (not exact_elsewhere or any(spans & phrases.get(k, set()) for k in local)):
            continue
        other = [k for k in texts if k not in local and strength[k] >= 0.53 and spans & phrases[k]]
        if not other:
            continue
        alt = max(other, key=lambda k: strength[k])
        if local and strength[alt] - best_local < 0.42:
            continue
        yield dict(reason="misbound" if local else "uncited", clause=line, cited=local, candidates=[alt])


def review(verdict, question, messages, attempt):
    """Recheck accepted prose. Never import a proposed reference into the answer."""
    if not verdict.passed or not verdict.citations or os.getenv("CIVIL_QA_ISSUE_CHECK") != "1" or not grounded.enabled():
        return
    texts = visible(messages)
    cited = {c.article_id for c in verdict.citations}
    issues = mapping(question, texts)
    findings: list[dict] = [dict(reason="unseen", cited=[key], candidates=[]) for key in sorted(cited - texts.keys())]
    findings.extend(_local_findings(verdict.answer, texts, cited))
    if os.getenv("CIVIL_QA_ISSUE_MIXED") == "1":
        findings.extend(mixed_findings(verdict.answer, texts, cited))
    # Topical overlap alone is weak. Only nudge once on distinct explicit subquestions.
    if len(issues) > 1:
        for issue in issues:
            distinctive = set(issue.terms).difference(*(i.terms for i in issues if i is not issue))
            if len(distinctive) >= 2 and not any(t in verdict.answer for t in distinctive):
                findings.append(dict(reason="unaddressed", issue=issue.ordinal, cited=[],
                                     candidates=list(issue.candidates)))
    verdict.issue_review = dict(visible=len(texts), issues=[dict(issue=i.ordinal, candidates=list(i.candidates))
                                                          for i in issues], findings=findings)
    if os.getenv("CIVIL_QA_ISSUE_PARAGRAPH") == "1":
        from .issue_paragraph import reconcile

        findings, linked = reconcile(verdict.answer, findings)
        verdict.issue_review.update(findings=findings, paragraph_linked=linked)
    actionable = [f for f in findings if f["reason"] not in {"unaddressed", "mixed_weak"} or attempt == 1]
    if not actionable:
        return
    rows = []
    for item in actionable[:3]:
        where = f"分问{item['issue']}" if "issue" in item else f"第{item['clause']}段" if "clause" in item else ""
        hint = "，请核对" + _names(item["candidates"]) if item["candidates"] else ""
        rows.append(where + _LABELS[item["reason"]] + " " + _names(item["cited"]) + hint)
    verdict.step, verdict.status = "issue_gap", "retry"
    verdict.checks.append("issue_gap")
    verdict.feedback = (
        "［验收反馈］按原稿句号、分号和换行定位，逐项核实：\n" + "\n".join(rows)
        + "\n候选不是结论。逐问核实主体、条件和例外，在对应判断旁写全实际依据。"
        "若证据不足，删除无依据的断言并说明缺口。保留其他有据分析，勿列条号清单。重新提交 submit_answer。"
    )
    verdict.answer = ""
    verdict.citations.clear()
