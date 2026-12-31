"""Fourth-round, opt-in provenance checks for *remaining* numeric occurrences."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
import re
from typing import TYPE_CHECKING

from ..corpus.cn_number import int_to_cn

if TYPE_CHECKING:
    from .anchor import AnchorReport


def unmatched(answer: str, sources: dict[str, str], pattern: re.Pattern[str]) -> list[str]:
    """Compare exact decimal amounts. Never equate a calendar month to thirty days."""
    def canonical(m: re.Match[str]) -> tuple[str, Decimal] | None:
        if len(m[1]) > 24:
            return None
        unit = m[2]
        value = Decimal(m[1])
        if unit in ("万", "万元"):
            return "元", value * 10000
        aliases = {"％": "%", "块": "元", "岁": "周岁", "天": "日"}
        return aliases.get(unit, unit), value

    available = {canonical(m) for text in sources.values() for m in pattern.finditer(text)}
    available.discard(None)
    return [m[0] for m in pattern.finditer(answer) if canonical(m) not in available]

_SENTENCE = re.compile(r"[^。；;！？!?\n]+[。；;！？!?]?")
_DOUBT = re.compile(
    r"未(?:曾|实际)?(?:支付|交付|付|给|交钱)|没(?:给|交|付)|假的|编的|不清楚|是否属实|计划|打算|"
    r"或(?=\s*\d)|实际只付了|又(?:支付|付|交)|已(?:全额)?退款|已经退还|已退回|改为|改成|"
    r"更正|说错|算错|记错|有误|笔误|不对|不是|并非|不确定|还是|或[者许]|记不清|不属实|"
    r"假[设如定]|如果|倘|若|大约|大概|可能|估计|假使|例如|比方|并未|否认|不实|"
    r"没[有付交]|尚未(?!收到(?:货|东西|商品|产品))|不曾|虚构|谎称|并没|未曾"
)
_RULE = re.compile(
    r"应付|应赔|赔款|最低|最高|起赔|补偿|应交|应缴|应给|赔金|赔额|赔钱|赔给|需付|"
    r"依[照据法]|按照|法定|规定|条文|应当|需要支付|赔[偿付]|主张|建议|请求|要求|"
    r"返还|退款|退还|翻倍|倍|上限|下限|标准|阈值|不得|比例|以上|以下|计算|合计|"
    r"至少|至多|超过|有权|足额|索要|抵扣|确认支付|《|[%％×=＋+*/÷]"
)
_SUBJECT = r"(我|你|您|对方|双方)?"
_TIME = r"(?:已(?:经)?|实际|已实际)?"
_PAYMENT = r"(定金|订金|押金|房租|租金|货款|价款|学费|彩礼|首付款|购房款)"
# Parse the complete comma-delimited clause. A matching amount alone cannot
# establish its role, payer, subject or the truth of the surrounding claim.
_AGE = re.compile(r"(我|你|您)(?:的)?(孩子|儿子|女儿|父亲|母亲)?(?:今年|目前|现在|已满|已|年龄为|的年龄为)?@")
_ELAPSED = re.compile(_SUBJECT + _TIME + r"(分居|离婚|结婚|失联|同居|工作|居住)(?:已(?:经)?|了|满)?@了?")
_COST = re.compile(r"(合同总价|合同总价款|总价款?|成交价|合同金额|价款|租金|房租)(?:为|是|共|人民币)?@")
_PAY = re.compile(
    _SUBJECT + _TIME + r"(支付|交付|实付|交|付|给了|转账|转账给对方|借入|借出|借给对方|收到|缴纳|充值|欠)"
    r"(?:了|的)?(?:" + _PAYMENT + r"(?:为|是)?)?(?:人民币)?@(?:的|作为)?" + _PAYMENT + r"?"
)
_ACTION = {"支付": "付", "交付": "付", "实付": "付", "交": "付", "缴纳": "付", "借给对方": "借出"}
_LABEL = {"房租": "租金", "总价款": "总价", "合同总价款": "总价", "合同总价": "总价"}
_CONTEXT = re.compile(r"^(?:根据|据|按)?(?:你|您)(?:所述|的描述|描述|陈述|所说|提到)(?:的|[：:])?")
_PREFIX = re.compile(r"(?:据|按|根据)?[你您](?:所述|所说|的描述|描述|陈述)|本案中?|题中")
_Fact = tuple[str, str, str, Decimal]


def uncertain(question: str) -> bool:
    return bool(_DOUBT.search(re.sub(r"\s+", "", question or "")))


_RESTATED = re.compile(
    r"(?:实际(?:上)?|其实|(?=实付))(?:我|对方|双方)?(?:已经|已)?(?:仅|只)?"
    r"(?:(?:支付|实付|转账|付款|交付|交|付)(?:了|的)?)?(?:金额|款项)?(?:为|是)?(?:人民币)?"
    r"[0-9零〇一二三四五六七八九十百千万两]+(?:\.[0-9]+)?(?:万元|元|块|万)"
)


def question_for_facts(question: str, pattern: re.Pattern[str]) -> str:
    """Exclude disputed payments from both fact routes without changing the answer."""
    if not question or uncertain(question):
        return ""
    # Group only outgoing payments. Omitted roles and payers cannot distinguish
    # two amounts, but an explicit different payer or purpose can.
    paid: dict[tuple[str, str], set[Decimal]] = {}
    positions = []
    restatements = []
    for fragment in re.finditer(r"[^，,。；;！？!?\n]+[。；;！？!?]?", question):
        clause = fragment[0]
        recognized = False
        for match in pattern.finditer(clause):
            if match[2] not in ("元", "块", "万元", "万"):
                continue
            # 等长替换仅用于比对付款主体及数额，不扩展最终正文的事实豁免语法。
            item = _fact(clause.replace("实际付款", "实际支付"), match, answer=False)
            if not item:
                continue
            recognized = True
            who, action, role, amount = item
            if action in {"付", "转账", "转账给对方"}:
                key = who, role
                paid.setdefault(key, set()).add(amount)
                positions.append((key, fragment.start() + match.start(), fragment.start() + match.end()))
        if not recognized and _RESTATED.search(re.sub(r"\s+", "", clause)):
            # A literal quote of the correction must not bypass the conflict.
            restatements.append(fragment)

    unparsed = bool(restatements) and (bool(paid) or len(restatements) > 1)
    disputed = set()
    for (who, role), values in paid.items():
        for (other, purpose), amounts in paid.items():
            if (who and other and who != other) or (role and purpose and role != purpose):
                continue
            if len(values | amounts) > 1:
                disputed.add((who, role))
                break
    if not disputed and not unparsed:
        return question
    # Keep all unrelated facts and their original sentence boundaries intact.
    masked = list(question)
    if unparsed:
        for fragment in restatements:
            for match in pattern.finditer(fragment[0]):
                if match[2] in ("元", "块", "万元", "万"):
                    start = fragment.start() + match.start()
                    masked[start:start + len(match[0])] = "¤" * len(match[0])
    for key, start, end in positions:
        if unparsed or key in disputed:
            masked[start:end] = "¤" * (end - start)
    return "".join(masked)


def _fact(sentence: str, m: re.Match[str], *, answer: bool) -> _Fact | None:
    if _DOUBT.search(sentence) or _RULE.search(sentence if answer else sentence[: m.start()]):
        return None
    left = max(sentence.rfind(c, 0, m.start()) for c in "，,") + 1
    if answer and left and not _PREFIX.fullmatch(sentence[: left - 1].strip()):
        return None
    tail = re.split("[，,]", sentence[m.end() :], 1)[0].strip().rstrip("。；;！!")
    before = sentence[left : m.start()].strip()
    if "@" in before + tail or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,6})?", m[1]):
        return None
    if answer:
        before = _CONTEXT.sub("", before, count=1)
    if m[2] in ("万", "块", "元"):
        tail = re.sub("^块钱?" if m[2] == "万" else "^钱", "", tail)
    clause = before + "@" + tail
    amount = Decimal(m[1])
    if amount <= 0:
        return None
    if m[2] in ("岁", "周岁"):
        age = _AGE.fullmatch(clause)
        if not age or "." in m[1] or amount > 125:
            return None
        who, role = age.groups("")
        action = "年龄"
    elif m[2] in ("年", "个月", "天"):
        period = _ELAPSED.fullmatch(clause)
        if not period or "." in m[1] or amount > 150 and m[2] == "年":
            return None
        who, action = period.groups("")
        role = m[2]
    elif m[2] in ("元", "块", "万元", "万"):
        if m[2] in ("万元", "万"):
            amount *= 10000
        if amount != amount.quantize(Decimal("0.01")):
            return None
        cost = _COST.fullmatch(clause)
        if cost:
            return "", "价款", _LABEL.get(cost[1], cost[1]), amount
        payment = _PAY.fullmatch(clause)
        if not payment:
            return None
        who, action, prefix, suffix = payment.groups("")
        if prefix and suffix:
            return None
        # Bare payment verbs may be proposals or commands rather than completed acts.
        if action not in ("欠", "收到", "实付") and not re.search("已|了|的|实际", before):
            if answer or action not in ("借入", "借出", "转账") or not sentence.endswith("。"):
                return None
        role = prefix or suffix
        if action == "给了":
            if not role:
                return None
            action = "付"
    else:
        return None

    if who == "我" and answer or who in ("你", "您") and not answer:
        return None
    actor = "我" if who in ("你", "您") else who
    return actor, _ACTION.get(action, action), _LABEL.get(role, role), amount


def _from_statute(sentence: str, start: int, m: re.Match[str], report: AnchorReport, sources: dict[str, str]) -> bool:
    """Only a directly cited, otherwise verbatim statutory clause can license an amount or multiplier."""
    if m[2] not in ("元", "倍") or not re.fullmatch("[1-9][0-9]{0,3}", m[1]):
        return False
    refs = [c.ref for c in report.ok if start <= c.ref.start < start + m.start()]
    if len(refs) != 1 or not refs[0].id:
        return False
    ref = refs[0]
    text = sources.get(ref.id or "", "")
    prefix = sentence[: ref.start - start].strip()
    if not text or prefix not in ("据", "按", "根据", "依", "依据", ""):
        return False
    base = ref.start - start + len(ref.raw)
    before = sentence[base : m.start()].strip().removeprefix("规定").lstrip("，,：:")
    after = sentence[m.end() :].strip().rstrip("。；;")
    if len(before) < 3 or re.search("[，,：:]", before + after):
        return False
    normalized = before + int_to_cn(int(m[1])) + m[2] + after
    return normalized in re.split("[，,。；;：:\\n]", text)


def reconcile_numbers(
    answer: str, question: str, report: AnchorReport, sources: dict[str, str], pattern: re.Pattern[str]
) -> None:
    """Check each occurrence separately, preserving all ambiguous residuals."""
    pending = Counter(report.missing_numbers)
    if not pending:
        return
    seen = Counter(m[0] for m in pattern.finditer(answer))
    # The preceding pass does not expose offsets. When only some of several
    # identical spellings remain, never guess which ones were already accepted.
    eligible = {raw for raw, n in pending.items() if n == seen[raw] and "\n" not in raw}
    facts: set[_Fact] = set()
    if question and not uncertain(question):
        for fragment in _SENTENCE.finditer(question):
            sentence = fragment[0]
            for m in pattern.finditer(sentence):
                if "\n" not in m[0] and (item := _fact(sentence, m, answer=False)):
                    facts.add(item)
    occurrence: Counter[str] = Counter()
    accepted = set()
    for fragment in _SENTENCE.finditer(answer):
        sentence = fragment[0]
        for m in pattern.finditer(sentence):
            if m[0] not in eligible:
                continue
            occurrence[m[0]] += 1
            item = _fact(sentence, m, answer=True) if facts else None
            if item and item in facts and sum(f[:3] == item[:3] for f in facts) == 1:
                report.fact_number_count += 1
            elif _from_statute(sentence, fragment.start(), m, report, sources):
                report.source_number_count += 1
            else:
                continue
            accepted.add((m[0], occurrence[m[0]]))
    unresolved = []
    occurrence.clear()
    for raw in report.missing_numbers:
        occurrence[raw] += 1
        if (raw, occurrence[raw]) not in accepted:
            unresolved.append(raw)
    report.missing_numbers = unresolved
