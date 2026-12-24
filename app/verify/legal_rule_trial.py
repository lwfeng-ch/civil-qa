"""有限的法条试点。规则只声明事实和命题，用户陈述与答稿分开处理。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..corpus.parser import Article
from .anchor import extract_refs
from .legal_rules import LAW, REVIEW, Branch, Fact, Rule, matches_source, validate_catalog


_NATURAL = Fact(
    "双方均为自然人",
    r"(?:双方|两人|俩|二人|我们|我和.{1,6}|出借人[和与]借款人)(?:均|都|全)?(?:是|为|属于)(?:普通)?(?:自然人|个人)|"
    r"(?:两个|两位)?(?:自然人|个人)之间|双方均系个人|"
    r"(?:双方|两人|俩|二人|我们|我和.{1,6})(?:各自|均|都|全)?(?:是|系)?(?:以|用)(?:各自)?个人名义|"
    r"(?:我|本人)(?:私下|私人|个人)?(?:向|找|跟|从)(?:朋友|同学|同事|邻居|亲友|亲戚)(?:私下|私人)?借(?:钱|款)|"
    r"(?:朋友|同学|同事|邻居|亲友|亲戚)(?:私下|私人|个人)?借(?:钱|款)?给我|私人之间(?:的)?借贷",
    r"(?:一方|双方|出借人|借款人|贷款人|借方|贷方).{0,6}(?:公司|法人|银行|单位|企业|非自然人|不是自然人)|"
    r"(?:银行|公司|企业|单位).{0,4}(?:贷款|借款|借给|放款)|并非自然人之间",
)
_MONEY = r"(?:借款|款项|钱|款|资金|借来的钱)"
_GIVE = rf"(?:交付|提供|发放|收到|拿到|给(?:了)?我|给借款人|支付)(?:了|这笔|该笔|过)?{_MONEY}|放款|到账"
_DELIVERY = Fact(
    "贷款人实际提供借款",
    rf"^(?!.*(?:借款人(?:向|给|把)|还款|还钱|担保人|中介|未|没|不曾|拒绝|打算|准备|计划|答应|承诺|将要|明天|下周|待转|尚在处理)).*?(?:{_GIVE}|"
    rf"(?:贷款人|出借人|对方).{{0,8}}(?:转给|转入|转到|汇入|打给|打到|转了|给了)(?:了)?(?:我|借款人|账户|钱|款)|"
    rf"{_MONEY}.{{0,5}}(?:已|已经|确实)(?:经)?(?:交付|转入|打到|给了|汇入)|"
    rf"{_MONEY}.{{0,5}}(?:打|汇|转|划|存)?(?:进|到|入)(?:了)?(?:我|你|借款人|对方)?(?:的)?(?:银行卡|卡上|账户|账上|帐户|帐上|手里)|"
    rf"{_MONEY}.{{0,4}}(?:打|汇|转)(?:给我|过来|给借款人)了|(?:已经|确已|确实)(?:收到|拿到)(?:了)?{_MONEY})",
    rf"(?:没(?:有)?|未(?:曾)?|不曾|并非|并没有|拒绝).{{0,5}}(?:{_GIVE}|转账|转给|打钱|给钱|给过钱|汇款|交付|支付)|"
    rf"{_MONEY}.{{0,4}}(?:没(?:有)?|未)(?:给|交|到|付|转|汇)|一分(?:钱)?(?:都|也)?没(?:给|收到|拿到)|没进(?:我|借款人)的账户",
)
_FORMED = (r"(?:借款)?合同[^尚未没不无]{0,14}?(?:成立|生效)"
           r"(?!(?:的)?(?:时|之日|日|前|后|当[年月日]|较[早晚]|早于|晚于))|借款关系[^未没不]{0,5}成立")
_NOT_FORMED = r"(?:借款)?合同.{0,6}?(?:未|没(?:有)?|不|不能|谈不上|并非)(?:实际|已经|当然|算|视为|能认定)?(?:成立|生效)"

_AGREED = r"(?:写明|写了|写着|约好|约定|载明|说好|明确写).{0,5}(?:要|应|须|需|支付|收取|给付|付)(?:支付|付)?(?:利息|息)"
_NO_RATE = Fact(
    "借期内未约定利息",
    r"^(?!.*(?:逾期|罚息)).*?(?:(?:没(?:有)?|未|从未|未曾)(?:约定|谈过|谈及|说过|写明|商定|约好|提及).{0,7}(?:利息|利率|付息|计息)|"
    r"(?:利息|利率|计息|付息).{0,4}(?:没有|没|未)(?:作出|作)?约定|未约定付息)",
    r"(?:利息|利率|付息).{0,5}(?:另有约定|有明确约定|约定(?:得)?不(?:明|清)|约定为|说不清)|"
    r"(?:明确约定|约定了|约好要).{0,5}(?:支付|利息|利率|付息)|约定(?:了)?(?:年|月|日)利率|" + _AGREED,
)
_UNCLEAR = Fact(
    "利息约定不明确",
    r"(?:利息|利率|付息|计息).{0,6}(?:不明|不清|含糊|模糊|没说清|未说清)|约定不明.{0,3}利息",
    r"(?:利息|利率)[^不]{0,4}(?:明确|清楚)|(?:没(?:有)?|未)约定.{0,5}利息|明确约定.{0,5}利息|" + _AGREED,
)
_SUPPLEMENT = Fact(
    "已达成补充协议",
    r"(?:已|能|可以|另行|又)?(?:经)?(?:达成|签订|签了|订立)(?:了)?补充协议|补充协议已签",
    r"(?:不(?:能|成)|无法|谈不成|达不成|没(?:有)?|未(?:能)?|未能).{0,9}(?:补充(?:协议|约定)?|协商一致)|补充(?:协议|约定|协商).{0,4}(?:不成|未达成|谈不拢)",
)
_FREE = r"(?:不(?:需(?:要)?|必|用|应|得|能)|无(?:需|须)|免于|不负).{0,8}(?:付息|计息|利息)|(?:没有|没|无|免)(?:借期内)?利息|无息|不计息|不付息|免息"
_PAY = (r"(?:应当|应|要|需(?:要)?|必须|可以|仍需|照常|得).{0,8}(?:支付|给付|承担|主张|收取|偿付|计收|付)"
        r"(?!.{0,6}逾期).{0,6}利息|(?:必须|应|需|要|可以|仍)付息|(?:有利息|有息|应计息)")
_INTEREST_EXCEPTION = rf"(?:逾期|罚息).{{0,6}}(?:{_FREE}|{_PAY}|为零|不收取|不用付|不支付)|(?:{_FREE}|{_PAY}).{{0,4}}(?:逾期|罚息)"
_FACTOR_RATE = r"(?:交易方式|交易习惯|市场利率).{0,14}(?:确定|计算|认定|支付|给付|计息)|(?:确定|计算)利息.{0,12}(?:交易方式|交易习惯|市场利率)"

_EXPIRED = Fact("租期届满", r"(?:租赁期限|租赁期|租期|租约|合同|租到).{0,6}(?:届满|期满|到期|已满|结束|到头|期届满)|租期到了|^期满后",
                r"(?:租赁期限|租赁期|租期|租约|合同).{0,6}(?:没(?:有)?|未|不到)(?:到期|满|届满|结束)")
_CONTINUE = Fact("承租人继续使用", r"(?:继续|一直|仍(?:然)?(?:在)?|还(?:在)?|接着|照常|又)(?:继续)?(?:住|租住|居住|使用|占用|租用|经营|用)|(?:未|没(?:有)?)搬(?:离|走|出去)",
                 r"(?:没有|没|不再|未|停止).{0,4}(?:住|使用|占用|续用)|已(?:经)?(?:搬走|搬离|退租|腾退|退还)")
_LANDLORD = r"(?:房东|出租人|出租方|房主|业主)"
_OBJECTION = Fact(
    "出租人提出异议",
    rf"{_LANDLORD}(?!.{{0,8}}(?:无|未|没|不反对)).{{0,12}}(?:异议|反对|拒绝|要求.{{0,4}}(?:搬|退|腾)|不同意见?|不允许)",
    rf"{_LANDLORD}.{{0,8}}(?:(?:没(?:有)?|未(?:曾)?|从未|无).{{0,4}}(?:异议|反对|阻止|意见|不同意见?)|不(?:反对|阻止))|"
    rf"{_LANDLORD}.{{0,4}}(?:明确)?(?<!不)(?:同意|允许)(?:续住|继续|续用)",
)
_LEASE = r"(?:原(?:租赁)?合同|租赁合同|原租约|租赁关系)[^不未没]{0,6}?(?:有效|存续|延续|继续履行)"
_END = r"(?:原(?:租赁)?合同|租赁合同|原租约|租赁关系).{0,5}?(?:失效|无效|终止|不再有效|不继续有效|不再存续|已解除|不再继续有效)"
_OPEN = r"(?:转为|改为|变为|成为|视为|属于|期限为|租期为|是|按)?不定期(?:租赁|合同)?"
_FIXED = r"(?:自动|当然|直接|仍|继续|按原|同等|维持|续(?:签|租|订|延)).{0,9}(?:原期|原租期|原期限|固定期|原定期限|[一二三四五六七八九十\d]+年)|(?:转为|为|是)固定期限|(?:不是|并非|不转为)不定期"
_RENT_KEYS = (_EXPIRED.key, _CONTINUE.key)

_START = Fact("继承已开始", r"继承(?:已经|已)?开始|(?:被继承人|父亲|母亲|老人|亲人|家人).{0,6}(?:去世|死亡|过世)", r"继承尚?未开始|被继承人尚?在世")
_HEIR = Fact("继承人·身份", r"(?<!被)继承人", r"(?:不是|并非|不属于|非)(?:法定)?继承人")
_GIFT = Fact("受遗赠人·身份", r"受遗赠人|(?:我|本人)(?:接受了遗赠|是遗赠受领人)", r"(?:不是|并非|不属于|非)受遗赠人")
_SILENCE = r"(?:没(?:有)?|未(?:曾)?|从未|不曾)(?:明确)?(?:作出|作|做出|做|以书面形式)?(?:任何)?(?:表示|表态|答复|回应|声明|表明)|保持沉默|一直沉默|什么也没说"
_SPOKE = r"(?:已(?:经)?|明确|书面|口头)(?:作出|作)?(?:了)?(?:表示|表态|答复|回应)|(?:表示|声明|表态|明确|书面|口头)(?:了)?(?:要|自愿)?(?:接受|放弃)"
_NO_WAIVER = Fact("继承人·未表示放弃", rf"(?:{_SILENCE})(?:放弃(?:了)?继承)?|(?:没(?:有)?|未|从未)(?:作出?|做出?)?(?:过)?放弃继承(?:的表示)?", r"(?:已|明确|表示|声明|书面|口头|决定)(?:经|了)?放弃(?:了)?继承|作出放弃继承的表示")
_WRITTEN = Fact("继承人·书面放弃", r"书面.{0,9}放弃|签署.{0,6}放弃继承|放弃继承.{0,4}书面", r"(?:没(?:有)?|未|非|无).{0,4}书面|口头.{0,6}放弃")
_BEFORE = Fact("继承人·遗产处理前", r"遗产.{0,5}(?:处理|分割|分配)(?:之|以)?前|遗产尚未(?:处理|分割)", r"遗产.{0,5}(?:处理|分割|分配)(?:之|以)?后|遗产已(?:经)?(?:处理|分割)")
_KNOW = r"(?:知道|得知|知晓|获悉|知悉)(?:自己|本人|我|这份|该笔|这笔)?(?:受(?:了)?遗赠|被遗赠|遗赠(?:一事|事实|内容)?)"
_KNOWN = Fact("受遗赠人·知道受遗赠", _KNOW, rf"(?:不|未|没(?:有)?|尚未){_KNOW}|仅知道.{{0,6}}(?:去世|死亡)")
_DAYS = r"(?:六十|60)(?:日|天)"
_LIMIT = Fact("受遗赠人·知悉后六十日届满", rf"^(?!.*(?:还差|再过|未满|不满|没满|不到|未到|尚未届满)).*?(?:{_KNOW}.{{0,12}}|自知悉.{{0,8}}|从那时起.{{0,6}}|^已(?:经)?)(?:超过|满|已过|过去|过了|届满|有){_DAYS}|{_DAYS}(?:期限)?已(?:经)?(?:届满|过去)|{_KNOW}.{{0,5}}(?:已|有)(?:6[1-9]|[7-9]\d|\d{{3,}}|六十[一二三四五六七八九]|[七八九]十[一二三四五六七八九]?)(?:日|天)",
              rf"(?:尚?未|不|没(?:有)?)(?:满|到|超过){_DAYS}|(?:还差|再过).{{1,4}}(?:日|天)才?满{_DAYS}|{_DAYS}(?:内|尚未届满)|(?:才|仅|只|刚)(?:过了?)?(?:[1-5]?\d|[一二三四五十]{{1,3}})(?:日|天)")
# 单独否认接受或放弃不等于完全沉默。两项都未表态才可作为沉默证据。
_NO_RESPONSE = Fact("受遗赠人·未作表示",
                    rf"(?:{_SILENCE})(?:(?:过)?(?:接受或放弃|放弃或接受)|(?!(?:过|要)?(?:接受|放弃)))",
                    rf"(?<!没)(?<!没有)(?<!未)(?:{_SPOKE})")
_DEEM = r"(?:视为|推定(?:为)?|认定为|算作?|当作|等同于|相当于|默认为|默认|已经|当然|自动|就是|意味着|构成|应属|应为)"
_ACCEPT = rf"{_DEEM}(?:已|已经|其)?(?:接受|同意)(?:了)?继承|继承人.{{0,7}}{_DEEM}接受$"
_WAIVE = rf"{_DEEM}(?:已|已经|其)?放弃(?:了)?继承|继承人.{{0,7}}{_DEEM}放弃$"
_LAPSE = rf"{_DEEM}(?:已|已经|其)?(?:放弃|拒绝)(?:了)?(?:受)?遗赠|受遗赠人.{{0,7}}{_DEEM}放弃$"
_RECEIVE = rf"{_DEEM}(?:已|已经|其)?(?:接受|取得)(?:了)?(?:受)?遗赠|受遗赠人.{{0,7}}{_DEEM}接受$"
_VALID_WAIVER = (r"放弃继承.{0,5}(?:生效|有效|成立)|有效放弃继承|"
                 r"放弃继承.{0,5}(?<!不)(?<!未)(?:满足|符合|具备).{0,5}书面(?:形式|要求)")
_INVALID_WAIVER = (r"放弃继承.{0,4}(?:无效|不生效)|"
                   r"(?:口头|口述|当面)[^不未没无非]{0,12}(?:满足|符合|等于|视为|相当于|算作?).{0,10}书面|"
                   r"(?:口头|当面)[^不未没无非]{0,6}放弃继承(?:就|即|也)?(?:生效|有效|成立)")

TRIAL_RULES = (
    Rule("civil-679", "1", LAW, 679,
         "自然人之间的借款合同，自贷款人提供借款时成立。",
         ("借款合同", "借条", "提供借款", "交付借款", "放款"), "借款合同成立时点", "自然人之间实际提供借款",
         (_NATURAL.key, _DELIVERY.key), ("非自然人之间", "仅有签字、借条不足以推断交付"), REVIEW,
         (_NATURAL, _DELIVERY), (
             Branch("借款合同成立", (_NATURAL.key, _DELIVERY.key), (), _FORMED, _NOT_FORMED + r"|借款合同.{0,4}无效"),
             Branch("借款合同尚未成立", (_NATURAL.key,), (_DELIVERY.key,), _NOT_FORMED, _FORMED),
         )),
    Rule("civil-680", "1", LAW, 680,
         "禁止高利放贷，借款的利率不得违反国家有关规定。\n\n借款合同对支付利息没有约定的，视为没有利息。\n\n"
         "借款合同对支付利息约定不明确，当事人不能达成补充协议的，按照当地或者当事人的交易方式、交易习惯、市场利率等因素确定利息；自然人之间借款的，视为没有利息。",
         ("借期利息", "利息", "无息", "付息", "计息"), "正常借期内的利息", "未约定或约定不明确且无法补充",
         (_NO_RATE.key, _UNCLEAR.key, _SUPPLEMENT.key, _NATURAL.key), ("逾期利息、罚息", "利率计算", "另有明确约定"), REVIEW,
         (_NO_RATE, _UNCLEAR, _SUPPLEMENT, _NATURAL), (
             Branch("借期无息（未约定）", (_NO_RATE.key,), (), _FREE, _PAY + "|" + _INTEREST_EXCEPTION),
             Branch("借期无息（自然人约定不明）", (_UNCLEAR.key, _NATURAL.key), (_SUPPLEMENT.key,), _FREE, _PAY + "|" + _INTEREST_EXCEPTION),
             Branch("其他主体按交易方式等确定利息", (_UNCLEAR.key,), (_NATURAL.key, _SUPPLEMENT.key), _FACTOR_RATE, _FREE),
         )),
    Rule("civil-734", "1", LAW, 734,
         "租赁期限届满，承租人继续使用租赁物，出租人没有提出异议的，原租赁合同继续有效，但是租赁期限为不定期。\n\n"
         "租赁期限届满，房屋承租人享有以同等条件优先承租的权利。",
         ("租赁期限届满", "租期", "续租", "继续使用", "不定期租赁"), "届满续用的租赁效力及期限", "期满续用且出租人未异议",
         (*_RENT_KEYS, "出租人没有异议"), ("出租人提出异议", "自动续原固定期限", "优先承租另论"), REVIEW,
         (_EXPIRED, _CONTINUE, _OBJECTION), (
             Branch("原租赁合同继续有效", _RENT_KEYS, (_OBJECTION.key,), _LEASE, _END),
             Branch("租赁期限为不定期", _RENT_KEYS, (_OBJECTION.key,), _OPEN, _FIXED),
         )),
    Rule("civil-1124", "1", LAW, 1124,
         "继承开始后，继承人放弃继承的，应当在遗产处理前，以书面形式作出放弃继承的表示；没有表示的，视为接受继承。\n\n"
         "受遗赠人应当在知道受遗赠后六十日内，作出接受或者放弃受遗赠的表示；到期没有表示的，视为放弃受遗赠。",
         ("继承人", "放弃继承", "接受继承", "受遗赠", "遗赠"), "继承与受遗赠的意思表示", "区分身份、起算、期限、表示形式",
         ("继承开始、未表示放弃或处理前书面放弃", "知道受遗赠后六十日届满未表示"),
         ("知悉起点不明、期限未满或已表示", "口头放弃或遗产已处理"), REVIEW,
         (_START, _HEIR, _NO_WAIVER, _WRITTEN, _BEFORE, _GIFT, _KNOWN, _LIMIT, _NO_RESPONSE), (
             Branch("继承人未表示视为接受继承", (_START.key, _HEIR.key, _NO_WAIVER.key), (), _ACCEPT, _WAIVE),
             Branch("继承人书面放弃继承", (_START.key, _HEIR.key, _WRITTEN.key, _BEFORE.key), (), _VALID_WAIVER, _INVALID_WAIVER),
             Branch("受遗赠人到期未表示视为放弃受遗赠", (_GIFT.key, _KNOWN.key, _LIMIT.key, _NO_RESPONSE.key), (), _LAPSE, _RECEIVE),
         )),
)
validate_catalog(TRIAL_RULES)


@dataclass(frozen=True)
class Hit:
    key: str
    value: bool
    turn: int
    text: str
    subject: str


@dataclass(frozen=True)
class Decision:
    claim: str
    state: str
    evidence: tuple[Hit, ...]
    missing: tuple[str, ...]
    conflicts: tuple[str, ...]
    excluded: tuple[str, ...]


_QUESTION = re.compile(r"是否|能否|可否|能不能|有没有|算不算|是不是|会不会|何时|如何|怎么办|吗|么|呢|[？?]")
_CONDITION = re.compile(r"如果|假如|假设|倘若|若是|若|假定|一旦|如(?=无|有|未|已|不|双方|房东|出租人|承租人)")
_UNCERTAIN = re.compile(r"不知道|不确定|说不清|没说清楚是否|不清楚|不记得|记不清|忘了|拿不准|无法确认|不能确定|可能|也许|据说|听说|好像|似乎|待核实")
_CORRECT = re.compile(r"更正|纠正|改口|改正|说错|记错|弄错|实际(?:上|情况)是|准确地说")
_QUOTES = re.compile(r'“[^”]*”|‘[^’]*’|「[^」]*」|"[^"]*"|《[^》]+》第[一二三四五六七八九十百千零\d]+条')
_SENTENCE = re.compile(r"[^。！？!?；;\n]+[？?]?")
_CLAUSE = re.compile(r"[^，,：:、]+")
_MATTER = re.compile(r"(?:第[一二三四五六七八九十百零两\d]+|另(?:外)?一|首|上(?:一)?|下(?:一)?)笔")
_ROLE = re.compile(r"(?<!被)继承人|受遗赠人")
_ACTOR = re.compile(r"[甲乙丙丁戊己庚辛壬癸ABCDEF](?:方|某)?|(?:弟弟|哥哥|姐姐|妹妹|邻居|家属|亲戚|朋友|其他人|他人|亲属)|小[\u4e00-\u9fff]|[\u4e00-\u9fff]某(?:某)?")


def _direction(text: str, yes: str, no: str) -> set[bool]:
    """同一位置的长否定优先，分开的正反陈述各自保留。"""
    spans = [(value, m.start(), m.end()) for value, pattern in ((True, yes), (False, no))
             for m in re.finditer(pattern, text)]
    return {value for value, start, end in spans
            if not any(other != value and left <= start and end <= right and (left, right) != (start, end)
                       for other, left, right in spans)}


_INTEREST_TOPIC = re.compile(r"利息|利率|计息|付息")
_RETRACT = (
    (r"利息|付息|利率|计息", (_NO_RATE.key, _UNCLEAR.key)),
    (r"补充协议|补充约定", (_SUPPLEMENT.key,)),
    (r"反对|异议|意见|同意", (_OBJECTION.key,)),
    (r"交付|到账|打款|转账|收到钱|放款", (_DELIVERY.key,)),
    (r"知悉|知道|得知|六十|60", (_KNOWN.key, _LIMIT.key)),
    (r"表态|表示|答复", (_NO_WAIVER.key, _NO_RESPONSE.key)),
)


def _contextual(previous: str, text: str) -> str:
    """只给省略成分补上紧邻的指代。命中证据始终保留用户原句。"""
    if (_INTEREST_TOPIC.search(previous) and not re.search(r"逾期|罚息", previous)
            and re.fullmatch(r"(?:我们|双方|当事人)?(?:均|都|也)?(?:没有|没|未)(?:作出|作)?约定(?:过)?", text)):
        return "利息" + text
    if (re.search(_LANDLORD, previous) and not _ACTOR.search(previous)
            and re.match(r"^(?:他|她|对方|其)?(?:也|并|一直|始终|从来|明确|至今)*(?:没|未|不|无|从未|提出|表示|反对)", text)):
        return "出租人" + text
    if re.search(_KNOW, previous) and re.match(r"^(?:现在|至今|已|还|从那时|过去|刚|才)", text):
        return "知道受遗赠后" + text
    return text


def _facts(rule: Rule, turns: tuple[str, ...], target: str = "") -> list[Hit]:
    # 逐笔隔离。问题和答稿可以指定核对对象，均不能新增事实。
    matters = {name for turn in turns for name in _MATTER.findall(turn)}
    if not target and turns:
        asked = {name for sentence in _SENTENCE.findall(turns[-1]) if _QUESTION.search(sentence)
                 for name in _MATTER.findall(sentence)}
        if len(asked) == 1:
            target = asked.pop()
    if (target and target not in matters) or (len(matters) > 1 and not target):
        return []
    hits: list[Hit] = []
    role = actor = previous = ""
    people: dict[str, str] = {}
    source_sentences = _SENTENCE.findall(rule.text)
    for turn, raw in enumerate(turns, 1):
        if re.match(r"^\s*(?:助手|助理|系统|assistant|system|tool)[:：]", raw, re.I):
            continue
        correcting = False
        correction_actor = ""
        matter = next(iter(matters)) if len(matters) == 1 else ""
        for sentence in _SENTENCE.findall(_QUOTES.sub("", raw)):
            if sentence.strip() in source_sentences:
                continue
            if re.search(r"规定|原文|法条|引述|对方说|助手说|^\s*(?:assistant|system)[:：]", sentence):
                continue
            for part in _CLAUSE.findall(sentence):
                text = part.strip()
                named = _MATTER.findall(text)
                if named:
                    matter = named[0] if len(set(named)) == 1 else None
                if matter is None or (target and matter and matter != target):
                    continue
                if _CONDITION.search(text):
                    break
                explicit = _ROLE.search(text)
                who = _ACTOR.search(text)
                if _CORRECT.search(text):
                    correcting = True
                    correction_actor = ""
                if correcting and who:
                    correction_actor = who.group() if len(set(_ACTOR.findall(text))) == 1 else ""
                resolved = _contextual(previous, text)
                previous = text
                if correcting and _UNCERTAIN.search(text):
                    # 先按本次更正点名的人解析。多人且未点名时不能沿用上一人的身份。
                    owner = explicit.group() if explicit else people.get(correction_actor, "")
                    subject = owner + correction_actor if correction_actor else ""
                    if not correction_actor and not who and len(people) <= 1:
                        subject = (owner or role) + actor
                    keys = {key for pattern, names in _RETRACT if re.search(pattern, resolved) for key in names}
                    hits = [h for h in hits if h.key not in keys or h.subject != (subject if "·" in h.key else matter)]
                    continue
                if (_QUESTION.search(text) or _UNCERTAIN.search(text)
                        or re.search(r"(?:不是|并非|并不|不能说)(?:完全)?(?:未|不|无|没)", text)):
                    continue
                if explicit:
                    role = explicit.group()
                    actor = who.group() if who else ""
                    if actor:
                        people[actor] = role
                elif who and role:
                    actor = who.group()
                    role = people.get(actor, "")
                for fact in rule.facts:
                    owner, sep, _ = fact.key.partition("·")
                    if sep and owner != role:
                        continue
                    # 只有明确适用于双方的共同身份陈述可跨笔使用。
                    if len(matters) > 1 and not matter and not re.search(r"双方|均为|都是|共同|均系", text):
                        continue
                    subject = (role + actor) if sep else matter
                    values = _direction(resolved, fact.yes, fact.no)
                    if values and correcting:
                        hits = [h for h in hits if (h.key, h.subject) != (fact.key, subject)]
                    for value in sorted(values):
                        hits.append(Hit(fact.key, value, turn, text, subject))
    return hits


def _decision(branch: Branch, hits: list[Hit]) -> Decision:
    keys = branch.require + branch.exclude
    evidence = tuple(hit for hit in hits if hit.key in keys)
    missing, conflicts, excluded = [], [], []
    subjects = {hit.subject for hit in evidence if hit.subject}
    for key in keys:
        values = {hit.value for hit in evidence if hit.key == key}
        if not values:
            missing.append(key)
        elif len(values) > 1:
            conflicts.append(key)
        elif (key in branch.require) not in values:
            excluded.append(key)
    if len(subjects) > 1:
        missing.append("需核对同一主体")
    state = "冲突" if conflicts else "排除" if excluded else "未知" if missing else "支持"
    return Decision(branch.claim, state, evidence, tuple(missing), tuple(conflicts), tuple(excluded))


def decide(rule: Rule, turns: tuple[str, ...]) -> tuple[Decision, ...]:
    """按定义顺序逐命题解释。轮次从 1 开始。排除条件同样需要用户明确说明。"""
    hits = _facts(rule, turns)
    return tuple(_decision(branch, hits) for branch in rule.branches)


_CONTRACT_TYPE = re.compile(r"(?:买卖|借款|租赁|赠与|承揽|劳动|服务|运输|建设工程|保管|委托|担保)合同")
_OTHER_PAYMENT = re.compile(r"预付款|预付费|货款|买卖合同|逾期付款|违约金|退款|返还价款|退还价款|逾期支付|工程款")
_LOAN = re.compile(r"借款|借期|放贷|贷款|借贷|借条|出借|借钱|借了|借给|借入")
_CASE = re.compile(r"本案|此案|本次|你(?:的|们)?|您的|你已|据此认定|因此|所以|该笔|实际情况")
_LIMITED = re.compile(r"不能(?:仅|直接|据此|当然|一概|简单|就此)|不可(?:仅|直接|据此)|无法(?:判断|确定|认定|推定)|不足以|尚难|还需核实|请(?:先)?(?:确认|说明|核实|补充)|需进一步")
_NEGATED = re.compile(r"(?:并非|不是|不应|不能|不宜|不代表|并不意味着|不等于|并不会|未必|不会)(?:当然|自动|直接|就)?$")


def _claims(rule: Rule, text: str) -> list[tuple[bool, tuple[int, ...]]]:
    """同一主张可由多个充分条件支持。较长的否定短语覆盖内嵌的肯定短语。"""
    found: dict[tuple[int, int], list[tuple[int, bool]]] = {}
    for i, branch in enumerate(rule.branches):
        for value, pattern in ((True, branch.positive), (False, branch.negative)):
            for match in re.finditer(pattern, text):
                reverse = bool(_NEGATED.search(text[:match.start()]))
                found.setdefault(match.span(), []).append((i, value != reverse))
    claims = []
    for (start, end), options in found.items():
        if any(a <= start and end <= b and (a, b) != (start, end) for a, b in found):
            continue
        # 正反方向都有定义时，要求命中与原句方向相同的分支，不能凭另一分支的排除倒推。
        positives = tuple(i for i, yes in options if yes)
        claims.append((bool(positives), positives or tuple(i for i, _ in options)))
    return claims


def _local_source(rule: Rule, sentence: str, cited: dict[str, Article]) -> bool:
    if not matches_source(rule, cited.get(rule.source_id)):
        return False
    return all(ref.no == rule.article_no and ref.law in (None, "民法典", rule.law)
               for ref in extract_refs(sentence))


def _feedback(rule: Rule, decision: Decision, reason: str) -> str:
    needs = decision.conflicts or decision.excluded or decision.missing
    detail = "、".join(needs) if needs else rule.scope
    return f"《民法典》第{rule.article_no}条，{decision.claim}：{reason}。请核对{detail}，说明适用条件或追问。"


def _premise(rule: Rule, prefix: str, claim: str) -> str:
    """条件只能从命题前的要件开始，不能借句尾的保留语把答稿事实当成用户更正。"""
    marker = _CONDITION.search(prefix)
    if marker:
        prefix = prefix[marker.end():]
    elif not (re.search(r"才(?:可|能|视为)", claim) or re.search(r"的情况下|为条件|的，$", prefix)):
        return ""
    first = _CLAUSE.search(prefix)
    if first and any(_direction(first.group(), fact.yes, fact.no) for fact in rule.facts):
        return prefix
    return ""


def _assess(rule: Rule, turns: tuple[str, ...], target: str, actor: str, premise: str) -> tuple[Decision, ...]:
    hits = _facts(rule, turns, target)
    if premise:
        # 假设与实际证据分开，沿用上下文中的角色，但只在条件推演内替换给定要件。
        assumed = [hit for hit in _facts(rule, (*turns, premise), target) if hit.turn > len(turns)]
        keys = {(hit.key, hit.subject) for hit in assumed}
        hits = [hit for hit in hits if (hit.key, hit.subject) not in keys] + assumed
    if actor:
        hits = [hit for hit in hits if "·" not in hit.key or hit.subject.endswith(actor)]
    return tuple(_decision(branch, hits) for branch in rule.branches)


def review_trial(turns: tuple[str, ...], answer: str, cited: dict[str, Article]) -> str:
    """逐主张核对有限范围内的正反结论、当前可用法源及各自的局部引文。"""
    context = "".join(turns)
    current = _CONTRACT_TYPE.findall(turns[-1]) if turns else []
    for rule in TRIAL_RULES:
        if not (any(topic in context + answer for topic in rule.topics) or rule.source_id in cited
                or any(branch.claim in answer for branch in rule.branches) or f"第{rule.article_no}条" in answer):
            continue
        default = decide(rule, turns)
        for sentence in _SENTENCE.findall(answer):
            # 原文属于法源陈述，不能作为用户的事实，也不能替后面的个案断言背书。
            quoted = sentence.strip() in _SENTENCE.findall(rule.text) and not _CASE.search(sentence)
            # “口头说明，就符合书面要求”是同一主张，保留前半句以判断形式是否错配。
            if re.search(r"口头|口述|当面", sentence) and "书面" in sentence:
                sentence = re.sub(r"[，,](?=(?:就|即|也|便|同样)(?:满足|符合|等于|算|视为))", "", sentence)
            target = actor = ""
            for fragment in _CLAUSE.finditer(sentence):
                clause = fragment.group()
                person = _ACTOR.search(clause)
                if person:
                    actor = person.group()
                if ("利息" in rule.topics and not _LOAN.search(clause)
                        and (_OTHER_PAYMENT.search(clause) or (_OTHER_PAYMENT.search(context + sentence)
                                                               and not _LOAN.search(context + sentence)))):
                    continue
                contracts = _CONTRACT_TYPE.findall(clause) or current
                if ("合同" in clause and contracts and any("合同" in topic for topic in rule.topics)
                        and not any(name in rule.topics for name in contracts)):
                    continue
                named = _MATTER.findall(clause)
                if named:
                    target = named[0] if len(set(named)) == 1 else ""
                if _QUESTION.search(clause) or _LIMITED.search(clause):
                    continue
                for positive, indexes in _claims(rule, clause):
                    prefix = sentence[:fragment.start()]
                    if re.search(_LANDLORD, answer):
                        prefix = re.sub(r"如无异议", "如果出租人无异议", prefix)
                        prefix = re.sub(r"(如果|若|假如)(?:其|他|她|对方)(?=未|没|无|不)", r"\1出租人", prefix)
                    premise = "" if re.search(r"本案|因此|所以|实际上|事实上", clause) else _premise(rule, prefix, clause)
                    actual = _assess(rule, turns, target, actor, premise) if target or actor or premise else default
                    decision = actual[indexes[0]]
                    if not _local_source(rule, sentence, cited):
                        return _feedback(rule, decision, "缺少对应的现行有效完整依据或该主张引文错配")
                    if quoted:
                        continue
                    role = _ROLE.search(clause)
                    if role and any("·" in key and not key.startswith(role.group() + "·")
                                    for key in rule.branches[indexes[0]].require):
                        return _feedback(rule, decision, "命题主体错配")
                    if not positive:
                        return _feedback(rule, decision, "该条不能支持此反向结论")
                    if not any(actual[i].state == "支持" for i in indexes):
                        failed = min((actual[i] for i in indexes), key=lambda d: len(d.missing))
                        return _feedback(rule, failed, f"事实判定为{failed.state}，无法认定该结论")
    return ""
