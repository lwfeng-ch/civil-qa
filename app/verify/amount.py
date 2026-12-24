"""限定场景的定金复算。只在核验副本上消去有位置、角色和依据的数值。"""
from __future__ import annotations

import re
from decimal import Decimal

CAP = '《民法典》#第586条'
PENALTY = '《民法典》#第587条'
_MONEY = r'(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?(?:万元|万|元)'
_VALUE = re.compile(_MONEY)
_UNPROVED = re.compile(r'[0-9一二三四五六七八九十百千万零两]+(?:\.\d+)?(?:元|块|万)|\d+[%％倍]|\d+[×÷+*/=\-]\d')
_FACT = re.compile(r'(?:总价(?:款)?|总金额|合同价(?:款)?|标的额|合同金额|成交价)(?:是|为|共|人民币|[:：])*(' + _MONEY + ')')
_PAID = re.compile(r'(?:交付|给付|支付|交|付|缴纳|缴|打)(?:了|过|的|给对方|人民币)*'
                   r'(?:(定金)(?:为|是|[:：])?)?(' + _MONEY + r')(?:(?:的|作为)?(定金))?')
_CLAIM = re.compile(r'(?:返还|退还|赔付|要求|主张|要回|索要|退回|退)(?:定金|共计|共|合计|我|人民币|给我|双倍|二倍|两倍|2倍|[:：])*(' + _MONEY + ')')
_UNCERTAIN = re.compile(r'假设|如果|假如|可能|若|未|没|拟|不曾|不算|否认|打算|准备|应付|应交|商定|说好|计划|[约近]|是否|并非|不是|尚欠')
_RATE = re.compile(r'不得超过主合同标的额的(?:百分之([一二三四五六七八九十]+)|(\d+)%)')
_DOUBLE = re.compile(r'收受定金的一方[^。；]*不能实现合同目的[^。；]*应当(双|二|两|2)倍返还定金')
_CN = '零一二三四五六七八九'
_IF = r'(?:若|如(?:果)?|假设|在此假定|前提|条件|须|需满足)'
_CAUSE = re.compile(_IF + r'[^。；！？]{0,40}?(?:收受(?:方|定金的?一方)|收取定金的?一方|卖方|卖家)'
                    r'(?:根本|严重)?(?:违约|不履行(?:债务)?|未履行(?:合同)?)，?(?:导致|致使?|造成|使)'
                    r'(?:合同目的(?:无法|不能)实现|(?:不能|无法)实现合同目的)')
_CONFLICT = re.compile(r'(?:付款|支付|给付|交付|付定金|买)(?:方|人|定金的?一方|家)(?:根本|严重)?违约|'
                       r'(?:未|没|不构成|没有)(?:实际)?(?:违约|实交|交付)|目的(?:可以|能够)实现|'
                       r'(?:请求|主张)(?:应当|可以|应予|应|不予|不)?(?:成立|支持)|(?:支持|驳回)(?:全部|该|其)?(?:请求|主张)|'
                       r'(?:结论|综上|总之|因此)[：:，]?(?:完全)?(?:不?可以|能|不能|成立|不成立|支持|不支持)(?:[。！；，]|$)')
_FULL = re.compile(r'(?:全额|全部|全款|全数|足额|实交额|实付额|如数).{0,10}(?:翻倍|[双二两2]倍|返还|退还|支持)|'
                   r'(?:[双二两2]倍|支持|返还|退还).{0,8}(?:全额|全部|全款|全数|实交额|实付额)')


def _yuan(value: str) -> Decimal:
    if not _VALUE.fullmatch(value) or len(value) > 23:
        raise ValueError('金额格式不明确')
    number = Decimal(value.rstrip('元万').replace(',', '')) * (10000 if '万' in value else 1)
    if number != number.quantize(Decimal('0.01')):
        raise ValueError('金额精度超过分')
    return number.normalize()


_NO_DELIVERY = re.compile(r'(?:卖方|卖家|出卖人|收受方)(?:尚|仍)?(?:未|没(?:有)?)(?:实际)?交付?(?:货物?|商品|设备|(?=[，。；？！,]|$))')


def _facts(question):
    prices, paid, claims = [], [], []
    text = _NO_DELIVERY.sub('', re.sub(r'\s+', '', question))
    if re.search(r'(?:假如|假设|如果|若)[^。；]*[交付].{0,12}定金', text):
        return None
    unpaid = re.compile(r'(?:未曾?|没(?:有)?|不曾)(?:实际)?(?:向.{1,8}?)?(?:交付?|支付|给付|付|缴纳?)')
    for part in re.split(r'[，。；？！、]|,(?!\d{3}(?:,|\.|万|元))', text):
        # 更正可以把定金前置，付款动作后还可带收款人。其他款项的否定不推翻实交。
        for action in unpaid.finditer(part):
            before, after = part[:action.start()], part[action.end():]
            subject = re.search(r'(定金|\w{1,2}款)(?:至今|仍然?|尚|并|还|也)*$', before)
            if (re.match(r'(?:给.{1,8}?)?定金', after) or (subject and subject[1] == '定金')
                    or (not subject and not after)):
                return None
        for rule, bucket in ((_FACT, prices), (_PAID, paid), (_CLAIM, claims)):
            for match in rule.finditer(part):
                if rule is _PAID and not (match[1] or match[3]):
                    return None
                if rule is not _CLAIM and _UNCERTAIN.search(part[:match.start()]):
                    return None
                tail = part[match.end():]
                if re.match(r'[0-9一二三四五六七八九十百千万零两角分余多.]|货款|尾款|左右|以上|以下', tail):
                    return None
                if rule is _PAID and re.search(r'不实|不属实|并非|不是|而非|尚未|未付|没付|补付|另付|仅为约定|还没', tail):
                    return None
                bucket.append(_yuan(match[2 if rule is _PAID else 1]))
    if len(prices) != 1 or len(paid) != 1 or len(claims) > 1 or min(prices + paid) <= 0:
        return None
    if len(_VALUE.findall(text)) != len(prices + paid + claims):
        return None
    return prices[0], paid[0], claims[0] if claims else None


def _percent(cn, digits):
    if digits:
        return int(digits)
    if '十' in cn:
        tens, ones = cn.split('十')
        return (10 * _CN.index(tens or '一')) + _CN.index(ones or '零')
    return _CN.index(cn)


def _rules(texts):
    rates = _RATE.findall(texts.get(CAP, ''))
    factors = _DOUBLE.findall(texts.get(PENALTY, ''))
    if len(rates) != 1 or len(factors) != 1:
        return None
    percent = _percent(*rates[0])
    if 0 < percent < 100:
        return Decimal(percent), Decimal(2)
    return None


def _calculation(facts, rules):
    price, paid, claim = facts
    percent, factor = rules
    cap = price * percent / 100
    if cap != cap.quantize(Decimal('0.01')):
        return None
    base = min(paid, cap)
    refund, excess = base * factor, paid - base
    total = refund + excess
    verdict = '' if claim is None else f'请求{claim:f}元{"不" if claim > total else ""}成立。'
    guide = (f'{verdict}上限：{price:f}元×{percent:f}%={cap:f}元；有效基数：{base:f}元；'
             f'双倍额：{base:f}元×{factor:f}={refund:f}元；超出部分：{paid:f}元-{base:f}元={excess:f}元；'
             f'合计：{refund:f}元+{excess:f}元={total:f}元。')
    return (price, paid, claim, percent, factor, cap, base, refund, excess, total), guide


# 独立成稿会替换整份答复，故要求每个分句都可归类。更正、另问和争议事实仍交给原流程。
_REQUEST = re.compile(
    r'(?:请问)?(?:我(?:们)?|买方|买家)?(?:是否|能否|能不能|可否|可不可以)?(?:可以|能|可|有权)?'
    r'(?:要求|请求|主张|让)?(?:对方|卖家|卖方|收受方)?(?:按)?'
    r'(?:[双二两2]倍(?:返还|退还|退回|退)|(?:返还|退还|退回|退)[双二两2]倍)(?:定金)?'
    r'(?:多少钱?|怎么算|' + _MONEY + r')(?:吗|呢)?')
_PRICE = r'(?:主?合同)?' + _FACT.pattern
# 只接受完整的购买陈述。任意汉字串可能吞掉同句中的另一项请求。
_PURCHASE = re.compile(r'(?:我(?:们)?)?(?:订购?|购买|购入|买)了?(?:一?[辆台件套批部间个])?'
                       r'(?:车|汽车|轿车|二手车|房|房子|房屋|商品房|二手房|机器|设备|机械设备|货物|商品|家具|家电|电脑|手机)'
                       r'(?:' + _PRICE + r')?')
_SELLER_EVENT = re.compile(
    r'(?:到(?:了)?(?:交货|交付|履行)(?:日|期|时))?(?:对方|卖家|卖方|商家|出卖人|收受方)(?:说|称|表示)?'
    r'(?:违约|(?:拒绝|不|未|没有)(?:履行|交货|发货|交付货物)|'
    r'(?:把|将)?(?:货物?|商品|标的物)?(?:已|已经)?(?:转卖给?|卖给|转让给)(?:他人|别人|第三人))了?')


def _single_deposit(text):
    parts = re.split(r'[，。；;]|,(?!\d{3}(?:,|\.|万|元))', text.rstrip('。？?'))
    request = parts.pop()
    if not _REQUEST.fullmatch(request):
        return False
    claim = _VALUE.search(request)
    if claim and (not _CLAIM.search(request) or _yuan(claim[0]) <= 0):
        return False
    payments = 0
    for index, part in enumerate(parts):
        if re.fullmatch(_PRICE, part) or _SELLER_EVENT.fullmatch(part):
            continue
        if index == 0 and _PURCHASE.fullmatch(part):
            continue
        paid = _PAID.search(part)
        if not (paid and paid.end() == len(part) and (paid[1] or paid[3]) and _yuan(paid[2]) > 0
                and re.fullmatch(r'(?:我(?:们)?|买方|买家)?(?:已(?:经)?|实际|实)?', part[:paid.start()])
                and re.search(r'已|实际|实交|实付|了|过', part)):
            return False
        payments += 1
    return payments == 1


def deposit_draft(question: str, texts: dict[str, str]) -> str | None:
    """仅据本轮题面与现行条文独立成稿。结果仍须从头核验。"""
    text = re.sub(r'\s+', '', question)
    try:
        rules = _rules(texts)
        if not rules or not _single_deposit(text):
            return None
        if ('实际交付定金时成立' not in texts[CAP] or '超过部分不产生定金的效力' not in texts[CAP]
                or '不履行债务或者履行债务不符合约定，致使不能实现合同目的' not in texts[PENALTY]):
            return None
        cap = f'定金{_RATE.search(texts[CAP])[0]}，超过部分不产生定金效力。<ref id="{CAP}"/>'
        condition = (f'若已实交定金，且收受方违约致合同目的不能实现，才可按有效定金双倍返还。<ref id="{PENALTY}"/>'
                     '若仍能实现合同目的，不能据此要求双倍返还。')
        if not _FACT.search(text):
            return f'请补充合同总价（主合同标的额）是多少？目前无法确定返还总额。\n\n{cap}\n\n{condition}'
        facts = _facts(question)
        calculation = _calculation(facts, rules) if facts else None
        if not calculation:
            return None
    except (ValueError, ArithmeticError):
        return None
    values, guide = calculation
    if values[-2]:
        basis = '实交额超过上限，不能按全部实交额翻倍。以下另假设超出部分按预付款退还。'
    else:
        basis = '实交额未超过上限，可按全部实交额翻倍。'
    steps = guide.replace('。上限', '。\n\n上限').replace('；', '；\n\n')
    return f'{condition}\n\n{cap}{basis}\n\n在上述前提下，{steps}'


def _proof(text, values):
    price, paid, claim, percent, factor, cap, base, refund, excess, total = values
    cause = _CAUSE.search(text)
    if not cause or not re.search(r'(?:实际交付|实交|已交|已付|实际支付)(?:了|的)?定金', text):
        raise ValueError('需列明实交定金、收受方违约致合同目的不能实现等前提')
    if excess:
        assumption = r'(?:超出部分|超额部分|差额|超额)(?:若|如|假设)?(?:可|能|可以)?按预付款(?:可|予以)?(?:退还|返还|退回)'
        if not (re.match(r'[，,]?(?:且|并且|并|同时)' + assumption, text[cause.end():])
                or re.search(_IF + assumption + '|' + assumption + r'(?:仅)?(?:为|是)假设', text)):
            raise ValueError('超额按预付款退还须作为单独假设')
        if re.search(r'预付款.{0,6}(?:不得|不予|必然|无条件|当然)|(?:超额|超出部分)不退', text):
            raise ValueError('超出部分能否退还须单独说明条件')
    # 实交额能否全部翻倍取决于上限，请求能否全额支持则取决于合计。
    support = re.compile(r'(?:不(?:能|可(?:以)?|应|予|得)?|无法)?(?:全额)?支持(?:全部|该|其)?(?:请求|主张)')
    for match in support.finditer(text):
        if claim is None or match[0].startswith(('不', '无法')) != (claim > total):
            raise ValueError('请求摘要与合计比较不符')
    summary = support.sub('', text)
    if claim is not None and claim > total and re.search(r'可获支持|请求(?:可以|能够|应当)成立|可全额支持|应予支持', summary):
        raise ValueError('请求超出合计')
    negative = r'(?:不能|不得|不可以?|不应|无法)'
    modifiers = r'(?:直接|要求|主张|获得|按|将|以|把|对|定金)*'
    for clause in re.split(r'[，。；！？?,？]', summary):
        for action in re.finditer(_FULL.pattern + r'|实交定金.{0,4}(?:翻倍|[双二两2]倍)', clause):
            prefix = clause[:action.start()]
            if re.search(r'(?:能否|是否|可否|能不能|可不可以)' + modifiers + '$', prefix):
                continue
            # “不能实现”修饰合同目的。只有紧接金额对象或翻倍动作的否定才改变方向。
            denied = bool(re.search(negative + modifiers + '$', prefix)
                          or re.search(negative + modifiers + r'(?:翻倍|[双二两2]倍|返还|退还)', action[0]))
            if '难道' in prefix:
                denied = not denied
            if denied != bool(excess) and (excess or re.search(r'翻倍|[双二两2]倍', action[0])):
                raise ValueError('全部实交额翻倍的判断与有效基数不符')
    # 限定式子的操作数、方向、单位和结果，不接受同值出现在另一个角色。
    money = '(' + _MONEY + ')'
    forms = [
        (r'(?:定金)?上限[：:=为是]*' + money + r'[×*](\d+)%=' + money, (price, percent, cap)),
        (r'有效(?:定金)?基数[：:=为是]*' + money, (base,)),
        (r'双倍(?:返还)?额[：:=为是]*' + money + r'[×*](\d+)倍?=' + money, (base, factor, refund)),
        (r'超出部分[：:=为是]*' + money + '[-−]' + money + '=' + money, (paid, base, excess)),
        (r'合计[：:=为是]*' + money + r'\+' + money + '=' + money, (refund, excess, total)),
    ]
    if claim is not None:
        forms.append((r'请求[：:]*' + money + ('不成立' if claim > total else '成立'), (claim,)))
    for pattern, expected in forms:
        matches = list(re.finditer(pattern, text))
        if not matches and not excess and (pattern.startswith('超出') or pattern.startswith('合计')):
            matches = list(re.finditer(pattern[:pattern.index('(')] + money, text))
            expected = (expected[-1],)
        if len(matches) != 1:
            raise ValueError('缺少唯一可核对的请求判断、算式或结果')
        match = matches[0]
        actual = tuple(Decimal(s) if s.isdigit() else _yuan(s) for s in match.groups())
        if actual != expected or re.match(r'[×÷+*/=\-]', text[match.end():]):
            raise ValueError('算式操作数、运算方向或金额不一致')
        text = text[:match.start()] + ' ' + text[match.end():]
    if _UNPROVED.search(text) or _CONFLICT.search(_NO_DELIVERY.sub('', support.sub('', text))):
        raise ValueError('存在未核对的额外数字或矛盾摘要')
    return text


def is_deposit_request(question: str) -> bool:
    question = re.sub(r'\s+', '', question)
    return bool('定金' in question and re.search(r'[双二两2]倍', question)
                and re.search(r'返|退|赔|要回', question) and _VALUE.search(question))


def _limited(text, pool, cited, question):
    gap = r'(?:合同)?(?:总价|价款|标的额|金额)' if not _FACT.search(question) else r'总价|价款|标的额|实交|交付|支付|精度'
    action = r'(?:确认|核实|补充|提供|明确)'
    deny = r'(?:无[需须]|不(?:必|用|需要)|没(?:有)?必要)'
    target = rf'(?:{gap})'
    # 称谓可以隔开否定词与动作，转折或后一个补问动作则结束其作用范围。
    between = rf'(?:(?!{action}|但|而是|请|需要)[^，。；！？,]){{0,8}}'
    negated = deny + between + action
    if re.search(negated + between + target + '|' + target + between + negated, text):
        raise ValueError
    if not re.search(rf'(?:{action}|缺少){between}{target}|{target}{between}(?:不明|未知|缺失|未给|待确认|未提供|是多少)', text):
        if not _FACT.search(question) or not re.search(r'(?:缺少|缺乏|未找到).{0,12}(?:依据|条文|规则)', text):
            raise ValueError
    if _FULL.search(text) or _CONFLICT.search(text) or re.search(r'肯定|一定能|必然|当然可以|无条件|应予支持', text):
        raise ValueError
    rates = _RATE.findall(pool.get(CAP, ''))
    rate = re.search(r'(?:上限(?:为|是|[:：])?|不得超过)(?:主合同标的额|合同总价)的?(?:百分之([一二三四五六七八九十]+)|(\d+)%)', text)
    if len(rates) == 1:
        if CAP not in cited or not rate or not 0 < _percent(*rate.groups()) == _percent(*rates[0]) < 100:
            raise ValueError
        text = text[:rate.start()] + ' ' + text[rate.end():]
    elif not re.search(r'(?:缺少|未找到).{0,12}(?:上限|依据|条文)', text):
        raise ValueError
    if _UNPROVED.search(text) or '百分之' in text:
        raise ValueError
    if len(_DOUBLE.findall(pool.get(PENALTY, ''))) == 1:
        if PENALTY not in cited or not _CAUSE.search(text) or not re.search(r'有效定金.{0,4}[双二两]倍返还|[双二两]倍返还有效定金', text):
            raise ValueError
    elif re.search(r'[双二两]倍返还', text) or not re.search(r'缺少.{0,12}(?:罚则|返还|依据|条文)', text):
        raise ValueError
    return text


def verify_amount(question: str, answer: str, pool: dict, cited: set[str]):
    """非目标题返回 None，目标返回（核验副本，修订原因）。"""
    if not is_deposit_request(question):
        return None
    text = re.sub(r'\s+', '', answer.replace('**', '')).replace('％', '%')
    try:
        facts = _facts(question)
        rules = _rules(pool)
        calculation = _calculation(facts, rules) if facts and rules else None
    except (ValueError, ArithmeticError):
        calculation = None
    if calculation is None:
        try:
            return _limited(text, pool, cited, re.sub(r'\s+', '', question)), ''
        except (ValueError, ArithmeticError):
            return answer, ('请核实总价和实交定金，列出缺口，不确定总额。引用池内规则说明定金上限是主合同标的额的多少，'
                            '若收受方违约致合同目的不能实现，按有效定金双倍返还。缺少依据请明确指出。')
    if not {CAP, PENALTY}.issubset(cited):
        return answer, '请同时引用池内定金上限和收受方双倍返还的依据，并保留计算。'
    values, guide = calculation
    try:
        return _proof(text, values), ''
    except (ValueError, ArithmeticError) as exc:
        return answer, f'{exc}。核实成立条件，按下列角色复算并保留算式，不要重复金额：{guide}'
