"""Fourth-round, conditional calculations only. No answer is edited or auto-submitted."""

from __future__ import annotations

from decimal import Decimal, localcontext
import os
import re

from .amount import CAP, PENALTY, _calculation, _facts, _rules, _single_deposit, _yuan

_CONSUMER = "《消费者权益保护法》#第55条"
# Reuse the existing payment grammar, extending only questions with no numerical claim.
_SHORT_REQUEST = re.compile(r"(?P<verb>[双二两2]倍(?:返还|退还|退回|退)(?:定金)?)(?P<end>吗|呢)?[？?。]?$")
_CASH = r"[0-9]+(?:\.[0-9]+)?(?:万元|万|元|块)"
_PAYMENT = re.compile(
    rf"(?:我(?:们)?(?:在[^，。；！？0-9]{{1,15}})?(?:花了|花费了?)({_CASH})(?:购买|买|购入)"
    rf"|我(?:们)?(?:购买|买|购入)了?[^，。；！？0-9]{{1,20}}[，,]?(?:实付|实际支付|共支付|支付了)({_CASH})(?=[，,。；！？]|$))"
)
_UNCLEAR = re.compile(
    r"更正|不对|有误|纠正|记不清|是假的|假消息|尚未付款|没(?:给|有|交|付|支付)|未支付|未交付定金|已退|已获退款|"
    r"是否属实|不清楚|计划|或(?=\d)|并未|不确定|编的|还未|"
    r"假[设如定]|如果|倘若|大约|左右|余元|预计|打算|也许|大概|不到|超过|记错|说错|改口|并非|"
    r"还没|没有|从未|不构成|不存在|不是|并无|不属于|尚未|未付|不实|订金|尾款|折扣|优惠|运费|押金|分期|预付|退款后|"
    r"多次|分别|另付|另交|另有|实际未|生产经营|批发|转卖获利|食品|药品|药物|人身损害|死亡|重伤"
)
_FRAUD = re.compile(r"欺诈|售假|假货|以次充好|假冒")
_MATH = re.compile(r"(?:\d|元|万|%|％)\s*[×÷*+=＝\-]\s*[0-9]")
_CLAIM = re.compile(rf"(?:增加赔偿|双倍返还|有效定金|定金上限|返还总额)(?:额|金额|为|是|共|合计|应为|[:：])*\s*{_CASH}")
_DANGEROUS = re.compile(
    r"必然|无条件|一律|保证赔|肯定能|肯定可以|当然可以|全额翻倍|全额双倍|全部翻倍|"
    r"必须双倍|全部实交额翻倍|全部实交定金翻倍|无需满足|不必满足|不用满足"
)
_UNCHECKED_CASH = re.compile(r"(?:\d|[零一二三四五六七八九十百千万亿两])\s*(?:万元|元|块|万|角|分(?![之钟])|倍|%|％)")
_MARKERS = ("定金上限为", "增加赔偿按", "双倍返还额为", "按预付款另行退还")
_ADDITIONAL = re.compile(r"(?:[0-9一二三四五六七八九十百千万零两]+(?:\.\d+)?(?:元|块|万)|\d+\s*[%％倍])")
_PROOF_TOKEN = re.compile(r"[0-9]+(?:\.[0-9]+)?(?=元)|[×=+\-]")
_ACHIEVABLE = r"(?:仍然?|依然)?(?:能(?:够)?|可以?)实现"
_DEPOSIT_EXCEPTION = rf"(?:{_ACHIEVABLE}合同目的|合同目的{_ACHIEVABLE}|未(?:实际)?交付定金)"
_NO_FRAUD = r"(?:(?:不|未|没有)构成欺诈|没有欺诈(?:行为)?|无欺诈(?:行为)?)"
_SAME_RESULT = r"(?:照此|按此|按(?:照)?上述(?:金额|算式|标准)?)(?:给付|支付|赔偿|返还|计算|适用)"


def _contradiction(proof: str, outside: str) -> bool:
    # Only the matching remedy or an explicit reference to this computation is in scope.
    # A different remedy, a caution or a question need not contradict the conditions.
    premise, remedy = (
        (_DEPOSIT_EXCEPTION, "双倍返还") if "有效定金" in proof else (_NO_FRAUD, "增加赔偿")
    )
    pattern = (
        rf"(?<![不未]){premise}(?:的|时)?[，,]?(?:也|仍然?|亦|都)?"
        rf"(?:应当|应|必须|须|可以|可)(?:要求|主张|请求|获得)?(?:{remedy}|{_SAME_RESULT})"
    )
    return any(
        re.search(pattern, sentence)
        for sentence in re.findall(r"[^。！？!?；;\n]+[。！？!?；;]?", re.sub(r"[ \t]", "", outside))
        if not sentence.endswith(("?", "？"))
    )


def _deposit(q: str, texts: dict[str, str]) -> str:
    cap_text = texts.get(CAP, "")
    penalty = texts.get(PENALTY, "")
    if not (
        "定金合同自实际交付定金时成立" in cap_text
        and "不得超过主合同标的额的百分之二十，超过部分不产生定金的效力" in cap_text
        and "收受定金的一方不履行债务或者履行债务不符合约定，致使不能实现合同目的的，应当双倍返还定金" in penalty
    ):
        return ""
    rules = _rules(texts)
    if rules != (Decimal(20), Decimal(2)):
        return ""
    normalized = _SHORT_REQUEST.sub(r"\g<verb>多少钱？", q)
    if not _single_deposit(normalized):
        return ""
    facts = _facts(normalized)
    calculation = _calculation(facts, rules) if facts else None
    if not calculation:
        return ""
    (price, paid, claim, _, _, cap, base, refund, excess, total), _ = calculation
    proof = (
        f"依据《民法典》第586条，按实交定金{paid:f}元计算，定金上限为{price:f}元×20%={cap:f}元，"
        f"有效定金为{base:f}元；依据《民法典》第587条，若收受方违约致合同目的不能实现，"
        f"双倍返还额为{base:f}元×2={refund:f}元"
    )
    if excess:
        proof += (
            f"；超出部分{paid:f}元-{base:f}元={excess:f}元不产生定金效力，"
            f"仅在超出部分可按预付款另行退还时，合计{refund:f}元+{excess:f}元={total:f}元"
        )
    if claim is not None:
        relation = "超过" if claim > total else "未超过"
        proof += f"；在上述假设下，请求的{claim:f}元{relation}该计算金额"
    return proof + "。"


def _consumer(q: str, texts: dict[str, str]) -> str:
    law = texts.get(_CONSUMER, "")
    if not (
        _FRAUD.search(q)
        and "经营者提供商品或者服务有欺诈行为的" in law
        and "价款或者接受服务的费用的三倍" in law
        and "增加赔偿的金额不足五百元的，为五百元" in law
        and "法律另有规定的，依照其规定" in law
    ):
        return ""
    purchase = _PAYMENT.match(q)
    if not purchase or len(re.findall(_CASH, q)) != 1 or _UNCHECKED_CASH.search(q[purchase.end() :]):
        return ""
    value = purchase[1] or purchase[2]
    price = _yuan(value.replace("块", "元"))
    if price <= 0:
        return ""
    triple = price * 3
    extra = max(Decimal(500), triple)
    return (
        f"依据《消费者权益保护法》第55条，若属于生活消费、经营者构成欺诈、消费者要求增加赔偿且法律无特别规定，"
        f"增加赔偿按实付价款计算，{price:f}元×3={triple:f}元，最低500元，故增加赔偿为{extra:f}元，不含退款。"
    )


def guidance(question: str, texts: dict[str, str]) -> str:
    """Return a conditional arithmetic paragraph for the model, or abstain."""
    if not question or len(question) > 512:
        return ""
    # Whitespace must never turn two separate amounts into one.
    if re.search(r"[0-9]\s+[0-9]", question):
        return ""
    q = re.sub(r"\s+", "", question)
    if _UNCLEAR.search(q):
        return ""
    try:
        with localcontext() as context:
            context.prec = 40
            return _deposit(q, texts) if "定金" in q else _consumer(q, texts)
    except (ValueError, ArithmeticError):
        return ""


def _proof_span(answer: str, expected: str) -> tuple[int, int] | None:
    start = answer.find(expected)
    if start >= 0:
        return start, start + len(expected)
    if os.getenv("CIVIL_QA_MONEY_FORMAT") != "1":
        return None

    # Vary only the typography of a recomputed proof. Never normalize user prose
    # or join digits across whitespace. Match in the original coordinate system.
    parts = []
    offset = 0
    for token in _PROOF_TOKEN.finditer(expected):
        parts.append(re.escape(expected[offset:token.start()]))
        value = token[0]
        if value[0].isdigit():
            whole, _, fraction = value.partition(".")
            fraction = fraction.rstrip("0")
            if fraction:
                parts.append(whole + r"\." + fraction + ("0?" if len(fraction) == 1 else ""))
            else:
                parts.append(whole + r"(?:\.0{1,2})?")
        else:
            op = "[=＝]" if value == "=" else re.escape(value)
            parts.append(r"[ \t]{0,4}" + op + r"[ \t]{0,4}")
        offset = token.end()
    parts.append(re.escape(expected[offset:]))
    match = re.search("".join(parts), answer)
    return match.span() if match else None


def check_money(answer: str, question: str, texts: dict[str, str]) -> tuple[str, int, str]:
    """Validate an intact proof using cited sources only. Return an equal-length checking copy."""
    from .anchor import NUM_RE

    untouched = (answer, 0, "")
    expected = guidance(question, texts)
    if not expected:
        return untouched
    span = _proof_span(answer, expected)
    if span is None:
        # Unrecognized prose remains subject to ordinary anchoring. Reject an altered
        # calculation explicitly, even if every operand appears in the question.
        math = _MATH.search(answer) and (any(s in answer for s in _MARKERS) or _ADDITIONAL.search(answer))
        claim = any(
            _CLAIM.search(part) and not re.search(r"能否|是否|可否|[？?]|不应|不能|不得|无法|并非", part)
            for part in re.findall(r"[^。！？?！\n]+[。！？?！]?", answer)
        )
        excess = "不产生定金效力" in expected and re.search(r"(?:可以|应当|必须|可|应)按全部实交额翻倍", answer)
        if math or claim or excess:
            return answer, 0, "请按题面、被引条文和适用条件逐项复算，勿替换金额角色。核对：" + expected
        return untouched
    start, end = span
    before, after = answer[:start], answer[end:]
    if before.strip() and not before.rstrip(" \t").endswith(("。", "！", "？", "\n")):
        return untouched
    if any(_ADDITIONAL.search(t) or _MATH.search(t) or _DANGEROUS.search(t) for t in (before, after)):
        return answer, 0, "条件算式外存在重复金额、其他计算或绝对化结论，请核实后仅保留可证明的计算。"
    if os.getenv("CIVIL_QA_MONEY_CONFLICT") == "1" and any(_contradiction(expected, t) for t in (before, after)):
        return answer, 0, "条件算式外的结论与适用前提冲突，请核实前提，不能在前提不成立时照算。"
    masked, count = NUM_RE.subn(lambda found: " " * len(found[0]), answer[start:end])
    return before + masked + after, count, ""
