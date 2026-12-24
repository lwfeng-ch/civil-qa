"""仅试验六条尚待法律审校的规则。缺少可绑定的陈述不等于反面事实。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..corpus.cn_number import cn_to_int
from ..corpus.parser import Article
from .anchor import extract_refs
from .legal_rules import catalog

_LEGACY = catalog(trial=False)
# 第 1176 条兼容检查只比第一款。目录审计和试点核源保留完整条文。
_RULES = {
    rule.article_no: "".join((rule.text.splitlines()[0] if rule.article_no == 1176 else rule.text).split())
    for rule in _LEGACY
}
TOPICS = {rule.article_no: rule.topics for rule in _LEGACY}
_REQUIRED = {rule.article_no: rule.conditions for rule in _LEGACY if rule.article_no in (677, 718, 726)}
_CLAIMS = {
    677: re.compile(r"实际(?:借款|用款|占用).{0,10}(?:利息|计息)|(?:利息|计息).{0,12}实际借款|仍按原期限计息"),
    718: re.compile(r"(?:视为|认定|推定|算作).{0,14}同意|(?:房东|出租人).{0,5}同意转租"),
    726: re.compile(r"(?:享有|有权|可|主张|无权|没有|不享有|有).{0,10}优先购买|优先购买权.{0,6}(?:成立|适用|享有)"),
}
_HOST = r"(?:出租人|房东)"
_UNSURE = re.compile(r"不清楚|不知道|不确定|不知是否|未确认|尚不明确|有无|是否|有没有|能否|可能|据说|听说")
_DISPUTE = re.compile(r"各执一词|争议|矛盾|说法相反|说法不一|说法不一致|各说各话")
_CORRECTION = re.compile(r"更正|纠正|说错了|改口|之前有误")
_SPEECH = re.compile(r"[“‘「『\"]|(?:对方|别人|朋友|律师|助手|系统|邻居|房东|出租人)(?:说|称|表示|认为)|(?:检索词|证据池|验收反馈)[：:]")
_HYPOTHESIS = re.compile(r"如果|假如|假设|假定|倘若|若|要是|比如|例如|只要|除非")


def matches_rule(number: int, text: str) -> bool:
    """只接受已核对的条文原句，忽略排版空白。"""
    normalized = "".join(text.split())
    if number == 1176:
        # 第二款另指组织者责任，不能把第一款的抗辩推给组织者。
        normalized = normalized.partition("活动组织者的责任")[0]
    return normalized == _RULES[number]


@dataclass(frozen=True)
class _Fact:
    turn: int
    offset: int
    clause: str
    supports: bool | None


def _loan(clause: str):
    paid, agreement = _REQUIRED[677]
    if re.match(r"(?:我|借款人)?(?:已经|已|刚刚|刚|确实)?提前(?:还清|清偿|还款|还贷|返还借款|偿还借款)", clause):
        yield paid, True
    elif re.search(r"(?:我|借款人).{0,3}(?:未|没|没有)提前", clause):
        yield paid, False
    if not re.search(r"另约|另.{0,6}约定|提前还款.{0,6}约定|约定.{0,12}(?:计息|利息)", clause):
        return
    if not re.match(r"(?:我们|双方|当事人|借贷双方|合同|借款合同|我和|并无|没有|无另|未另)", clause):
        return
    if re.search(r"(?:无|没有|未|未曾|没).{0,10}(?:另约|约定)", clause):
        yield agreement, True
    elif re.search(r"有效.{0,3}约定|约定.{0,8}有效|另有有效|仍按原", clause) and "无效" not in clause:
        yield agreement, False
    else:
        yield agreement, None


def _sublet(clause: str, known: bool):
    knowledge, elapsed, silence = _REQUIRED[718]
    landlord = re.match(rf"^{_HOST}", clause)
    notice = re.search(r"知悉|知道|知情|得知", clause)
    if landlord and notice and "转租" in clause:
        known = not re.search(r"不知|并未|没有|尚未", clause)
        yield knowledge, known
    if known and not re.search(r"租期|租约|合同|房租", clause):
        linked = landlord and notice or re.match(r"距今|现在已|知悉后|知情后|至今|已经过去|已过", clause)
        months = re.search(r"(?<![零一二两三四五六七八九十百\d])([零一二两三四五六七八九十百]{1,5}|\d{1,3})个?月(?!内)", clause)
        if linked and months and not re.search(r"第|异议|反对", clause):
            count = cn_to_int(months[1].replace("两", "二"))
            yield elapsed, count >= 6 and not re.search(r"不到|未满|不满", clause)
        elif linked and "半年" in clause:
            yield elapsed, not re.search(r"不到|未满|不满|半年内", clause)
    if not landlord or not re.search(r"异议|反对", clause):
        return
    if re.search(r"(?:未|无|没有|没|从未|不曾).{0,6}(?:异议|反对)", clause):
        if re.search(r"一直|从未|始终|至今|期间|(?:六|6)个月内|半年内", clause):
            yield silence, True
    elif re.search(r"当月|当时|当即|立即|马上|期间|(?:六|6)个月内|半年内|第[一二三四五六1-6]个?月", clause):
        yield silence, False
    else:
        yield silence, None


def _sale(clause: str):
    sale, equal, coowner, family, retained = _REQUIRED[726]
    if re.match(_HOST, clause) and re.search(r"出售|出卖|卖掉|卖给", clause) and re.search(r"承租|租赁|我租", clause):
        yield sale, not re.search(r"不卖|不出售|未出售|不出卖|并非|赠与", clause)
    if re.match(r"我(?:愿|要|可以|同意|不|已)|承租人|租客", clause):
        if "同等条件" in clause and "买" in clause:
            yield equal, not re.search(r"不愿|不以|不能|不同意|没有", clause)
        if "放弃" in clause:
            yield retained, bool(re.search(r"未放弃|没有放弃|没放弃|并未放弃", clause))
        if re.search(r"(?:通知后|接到通知).{0,6}(?:十五|15)日内未明确表示购买", clause):
            yield retained, False
    if "按份共有人" in clause and re.search(r"行使|行权|主张|没有按份共有人", clause):
        yield coowner, bool(re.search(r"没有|未|无|不行使|不主张", clause))
    if re.search(r"买方|买受人|购房人|卖给", clause) and re.search(_HOST, clause) and "亲属" in clause:
        if re.search(r"没有亲属|无亲属|不是.{0,8}近亲属|非.{0,8}近亲属", clause):
            yield family, True
        elif "近亲属" in clause:
            yield family, False


def _statements(turns: tuple[str, ...], number: int) -> dict[str, list[_Fact]]:
    from ..consultation import is_process_message

    facts: dict[str, list[_Fact]] = {}
    landlord = False
    for i, turn in enumerate(turns):
        if is_process_message(turn):
            continue
        # 保留原句坐标。用户自己加的标题也可用全角括号，不能因此丢掉更正。
        turn = re.sub(r"<evidence\b.*?(?:</evidence>|$)", lambda m: " " * len(m[0]), turn, flags=re.S | re.I)
        corrected = False
        heading = re.match(r"\s*［([^］\n]+)］", turn)
        if heading and not _HYPOTHESIS.search(heading[1]):
            corrected = bool(_CORRECTION.search(heading[1]))
            turn = " " * heading.end() + turn[heading.end():]
        for sentence in re.finditer(r"[^。！？!?；;\n]+[？?]?", turn):
            if _HYPOTHESIS.search(sentence[0]) or _SPEECH.search(sentence[0]):
                continue
            for part in re.finditer(r"[^，,：:]+", sentence[0]):
                raw = part[0].strip()
                if _CORRECTION.search(raw):
                    corrected = True
                    raw = re.sub(r"^.*?(?:更正|纠正|说错了|改口|之前有误)(?:一下)?", "", raw)
                if not raw or raw.endswith(("？", "?", "吗", "呢")):
                    continue
                if raw in ("我是出租人", "我是房东"):
                    landlord = True
                if landlord and number == 718:
                    raw = re.sub(r"^我(?=已|早|知|从|一直|未|在)", "出租人", raw)
                if _DISPUTE.search(raw) or _UNSURE.search(raw):
                    # 更正为未知撤销对应旧值，单纯问句和假设不提供新证据。
                    topics = {677: ("约定|另约", "提前"), 718: ("异议|反对", "个月|半年", "知悉|知道"),
                              726: ("放弃", "亲属", "共有人", "同等条件", "出售|出卖")}
                    for pattern, slot in zip(topics[number], reversed(_REQUIRED[number])):
                        if re.search(pattern, raw):
                            if _DISPUTE.search(raw) or corrected:
                                values = (True, False) if _DISPUTE.search(raw) else (None,)
                                facts[slot] = [_Fact(i, sentence.start() + part.start(), part[0], b) for b in values]
                            break
                    continue
                if number == 677:
                    updates = _loan(raw)
                elif number == 718:
                    updates = _sublet(raw, bool(facts.get(_REQUIRED[718][0])))
                else:
                    updates = _sale(raw)
                for slot, value in updates:
                    if corrected:
                        facts.pop(slot, None)
                    facts.setdefault(slot, []).append(_Fact(i, sentence.start() + part.start(), part[0], value))
            corrected = False
    return facts


def _state(turns: tuple[str, ...], number: int) -> tuple[str, str]:
    facts = _statements(turns, number)
    missing = []
    excluded = []
    for slot in _REQUIRED[number]:
        values = {fact.supports for fact in facts.get(slot, ())}
        if {False, True} <= values:
            return "冲突", slot
        if not values or None in values:
            missing.append(slot)
        elif False in values:
            excluded.append(slot)
    if excluded:
        return "排除", "、".join(excluded)
    return ("未知", "、".join(missing)) if missing else ("支持", "")


def _claims(answer: str, number: int):
    # 逐段排除可核实的法条引述，另行检查后面追加的个案适用。
    answer = "".join(answer.split()).replace(_RULES[number], "")
    for section in re.split(r"[。！!；;\n]|[，,](?=然而|本案|实际上|所以本案|但本案)", answer):
        if section.endswith(("？", "?")) or not _CLAIMS[number].search(section):
            continue
        # “未提出异议”是理由，“不能推定同意”才是否定结论。
        for part in re.finditer(r"[^，,：:？?]+", section):
            clause = part[0]
            if not _CLAIMS[number].search(clause) or _UNSURE.search(clause):
                continue
            # 后续分句的条件不能回溯限定已经给出的个案结论。
            if re.search(r"若|如果|除非|假设|除.{1,24}外|只有|才可|的情况下|为前提|时[，,]|的[，,]视为", section[:part.end()]):
                continue
            if re.search(r"请确认|须核对|需核实|尚无法|不能确定|不能仅据|不能直接确定|并不必然", clause):
                continue
            yield not re.search(r"不能|不得|不应|不可|无法|不享有|不具有|没有|无权|并非|不成立|仍按原期限", clause)


def _asserts(unit: str, outcome: str) -> bool:
    # 只取同一分句中结论前的否定。后面的“不得免责”并未否定过失例外。
    negative = r"不能|不得|不可|不是|并非|不等于|不代表|不必然|不意味着|不当然|不适用|无法适用"
    for match in re.finditer(outcome, unit):
        before = re.split(r"[，,：:]", unit[:match.start()])[-1]
        if not re.search(negative, before):
            return True
    return False


def _duty_error(number: int, unit: str) -> str:
    if _asserts(unit, r"(?:一律|绝对|一概)(?:免责|不赔|不担责|不承担)"):
        return "请保留本条限定条件，不能概括为绝对免责。"
    if number == 1217:
        if _asserts(unit, r"全责|全部(?:赔偿)?责任|全额赔偿"):
            return "不减轻责任不能推出当然全责。"
        if _asserts(unit, r"无须赔偿|不承担赔偿责任"):
            return "符合条件时减轻责任，并非免除。"
    if number == 1176:
        if re.search(r"组织者|主办方", unit) and _asserts(unit, r"免责|不承担|不担责"):
            return "其他参加者的抗辩不直接适用于组织者。"
        if _asserts(unit, r"也免责|仍免责"):
            return "限有一定风险的文体活动及其他参加者，须保留故意或者重大过失例外。"
    if number == 184:
        if re.search(r"路人|旁人|第三人|他人财物", unit) and _asserts(unit, r"免责|不承担|不担责"):
            return "受助人损害的规则不能直接覆盖第三人。"
        if re.search(r"故意|重大过失", unit):
            denied = r"(?:未|没有|并无|不)(?:明文|明确)?(?:规定|列|设|存在)|不存在|(?:不得|不能|无需).{0,8}(?:增加|附加|类推|引入|套用)"
            if not re.search(denied, unit):
                return "自愿紧急救助致受助人损害，本条未规定故意或重大过失例外。"
    return ""


def _review_duties(requested: set[int], answer: str, valid: set[int]) -> str:
    active = None
    errors = []
    for unit in re.split(r"[。；;！？\n]|[，,]但(?=根据|若|如果|救助)", answer):
        explicit = {n for n in requested if any(word in unit for word in TOPICS[n])}
        cited = {ref.no for ref in extract_refs(unit)} & requested
        if len(explicit) == 1:
            active = next(iter(explicit))
        elif len(cited) == 1:
            active = next(iter(cited))
        grouped = re.search(r"(?:三者|三项|三条|以上|上述).{0,10}(?:均|都|一律)", unit)
        subjects = requested if grouped else explicit or ({active} if active else set())
        for n in sorted(subjects):
            reason = _duty_error(n, unit)
            if not reason and re.search(r"免责|不赔|承担|减轻|担责", unit) and (n not in valid or cited and n not in cited):
                reason = "请核对该项对应的现行原文及实际引文。"
            if reason:
                errors.append(f"第{n}条{TOPICS[n][0]}：{reason}")
    return "".join(dict.fromkeys(errors))


def review_facts(turns: tuple[str, ...], answer: str, cited: dict[str, Article]) -> str:
    """核对命中的适用结论，仅返回定向修订意见，不代写个案结论。"""
    question = "\n".join(turns)
    requested = {n for n, words in TOPICS.items() if any(word in question for word in words)}
    if 726 in requested and not re.search(r"租|房屋|房东", question):
        requested.remove(726)
    if not requested:
        return ""
    valid = {n for n in requested if (article := cited.get(f"《民法典》#第{n}条"))
             and article.law in ("中华人民共和国民法典", "民法典") and article.article_no == n
             and matches_rule(n, article.text)}
    answer = answer.replace("**", "")
    for n in sorted(requested & _REQUIRED.keys()):
        claims = list(_claims(answer, n))
        if not claims:
            continue
        if n not in valid:
            return f"第{n}条{TOPICS[n][0]}缺少可核对的现行原文引文，请先核对依据或收窄结论。"
        state, detail = _state(turns, n)
        if state == "支持" and all(claims) or state == "排除" and not any(claims):
            continue
        guidance = {"冲突": "请指出争议，核对原始材料。", "未知": "请追问缺失条件或分别说明两种可能。",
                    "排除": "不能直接适用一般规则，请保留例外并核对其效果。", "支持": "请核对一般规则，避免反向断言。"}
        return f"第{n}条{TOPICS[n][0]}，{state}（{detail or '一般条件已提供'}）。{guidance[state]}"
    duties = requested - _REQUIRED.keys()
    return _review_duties(duties, answer, valid) if duties else ""
