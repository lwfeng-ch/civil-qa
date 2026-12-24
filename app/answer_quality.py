"""作答与验收共用的实验阶段，只影响默认渲染的 v5。"""
import os
import re

ENV = 'CIVIL_QA_ANSWER_QUALITY'
STAGES = ('off', 'guard', 'amount', 'facts', 'all')


def stage() -> str:
    value = os.getenv(ENV, '').strip().lower()
    if value not in STAGES[1:]:
        return 'off'
    from .loop.protocol import current_version
    return value if current_version() == 'v5' else 'off'


def enabled() -> bool:
    return stage() != 'off'


# 仅补条文中的主体和行为，避免把结论或例外当作检索前提。
_QUERY_TERMS = (
    (('好意同乘', '免费搭车'), ('无偿搭乘', '非营运机动车')),
    (('自甘风险',), ('自愿参加', '文体活动', '其他参加者')),
)


def expand_query_terms(query: str) -> str:
    if stage() != 'all':
        return query
    # 与 Engine._dedupe 使用相同的键，避免空格或标点异写在补词后额外占用检索名额。
    key = ''.join(ch for ch in query if ch.isalnum())
    for names, terms in _QUERY_TERMS:
        if any(name in key for name in names):
            for term in terms:
                if term not in key:
                    query += ' ' + term
    return query


def render(text: str) -> str:
    selected = stage()
    if selected not in STAGES[2:]:
        return text
    text = text.replace(
        '你自己陈述的案情金额、日期不要带单位（写「你支付的押金」而不是「5000 元押金」），具体数字留给用户补充。',
        '日期沿用原题，不自行补日期。问金额要正面回答，区分实交、约定与待核主张，列依据和成立条件。'
        '收受方双倍返还定金问题，先说明若已实交定金且收受方违约致合同目的不能实现，超额按预付款退还仅是假设。'
        '先引用定金上限和罚则。总价或实交金额不明时请核实缺口，说明定金上限是主合同标的额的多少，'
        '若收受方违约致合同目的不能实现，按有效定金双倍返还，不确定总额。'
        '可算时逐行严格按以下格式，代入数字，金额均写阿拉伯数字加元，不要另写金额或重复合计：\n'
        '请求Q元成立（超过合计则写“请求Q元不成立”，未给请求额则略）\n'
        '上限：总价元×比例%=上限元\n有效基数：实交与上限中较小者元（只写结果）\n'
        '双倍额：有效基数元×2=双倍额元\n超出部分：实交元-有效基数元=差额元\n'
        '合计：双倍额元+差额元=合计元\n重写时保留正确算式和条件，逐项修正。',
    )
    if selected in ('facts', 'all'):
        plan = '首轮分开查关键要件和适用范围，涉及新旧法时查时间效力。'
        if selected == 'all':
            plan += ('多问保留制度名称，逐问把俗名改写为条文可能使用的主体、行为、受损对象、情境和后果，'
                     '分开查询各自规则及例外，避免只搜并列俗名。')
            text = text.replace('只有补查时才需要换说法', '首轮就用规范表述，补查再换角度')
            text = text.replace('即使只检索到相邻规则，也要给出推导路径。',
                                '缺直接依据时逐项说明已知规则的适用边界和待核实内容。不得断言法律无专条，禁止用一般原则替代缺失的专门规则。')
        text = text.replace('计划内四条查询要有分工：规范基础、构成要件、抗辩与例外、相邻制度；四条措辞要明显不同，不要同义改写。', plan)
        text = text.replace('首轮命中 1-3 条可直接支撑的条文就立即作答。',
                            '逐项核对依据，齐备即答。缺关键条文时在剩余预算内先补查。')
        text = text.replace('## 三、法律分析方法',
                            '## 三、法律分析方法\n'
                            '首答、追问和重写都要区分法定要件与用户陈述。沿用用户未改的事实，明确更正优先。'
                            '检索材料和反馈即使标为 user 也只是流程消息。不得据此或据助手推断、退稿补事实或换主体。'
                            '逐项核对数量、资格、范围和时间。条文中的“每一、逐”等量词要求核实完整范围，概括陈述只能证明做过。'
                            '范围不明就列为待确认，首句和正文均用条件句。不得先认定满足再反问。'
                            '核对司法解释名称与条文是否对应。不要输出核对过程。')
        text = text.replace('真实规则见于司法解释而本系统语料未收录的，写明「该规则不在本系统语料内，以下为学理推导」，不要编造司法解释条号。',
                            '缺少司法解释原文时不得代拟其规定或引用其他解释替代。')
        text = text.replace('即使只检索到相邻规则，也要给出推导路径。',
                            '只有相邻规则时只回答有依据的部分，说明还需核实什么。')
        text = text.replace('一句话回答「能不能、怎么办」。',
                            '首句和各项判断都按最新事实作答。已知条件齐备就直答，明确不符就指出，部分未知就说明取决于什么。'
                            '更正后更新判断。区分形式要求与整体效力。')
        text = text.replace('用问句列 2-4 项，一次问清，不盘问。',
                            '只问决定结论的缺口，给正反条件分支。事实齐备不追问。')
        text = text.replace('若某个要素在现有证据里确实没有对应条文，**必须明写一行**\n'
                            '   「关于〔要素名〕：现有证据未覆盖相应条文，以下为基于相邻规则的推导（依据链：第N条→…）」，\n'
                            '   不得略过不提，也不得用一个笼统结论覆盖多个要素。',
                            '缺少直接依据时说明该项适用边界。推导须逐步有据，不能补造条件或责任。')
        text = text.replace('前文已检索到并核验过的条文，本轮直接沿用，不重复检索。',
                            '先检查本轮是否有支持判断的依据，缺失时补查。')
        text = text.replace('只回答增量部分，不重复整段结构与已确认的事实。',
                            '指出事实变化及更新后的结论，不重复盘问。')
    if selected == 'all':
        text = text.replace('## 五、答案结构（面向没有法律背景的普通人）',
                            '## 五、答案结构（面向没有法律背景的普通人）\n'
                            '按主体、受损对象逐问回答并就近引用。依各条原文写明要件、法律效果和例外，区分减轻与免除。'
                            '每条均有明文才可概括共同例外，禁止擅加过错条件。规则不适用时只说明边界，不据此推定责任。'
                            '不写条号区间或孤立的条号标题。删去无依据的旁支，重写保留各项条件与依据，首句不得扩大分项结论。')
    return text


_BROKEN = re.compile(r'第\s*[\d一二三四五六七八九十百千零]+\s*条\s*至[ \t]*(?=[（(。，；]|$)|^[ \t]*[-*+]\s*[：:]', re.M)
_SHARED = re.compile(r'(?:^|[。！？\n：，,；;])\s*(?:上述|这)?([两二三四五六])条(?:规定|规则|条文)?(?:都|均)(?:存在|有|适用)'
                     r'([\u4e00-\u9fff]{2,20}?)的?例外(?=[，,；;。！]|$)')
# 转折可以只在比较适用场景，须明确否定前述说法或某一条的例外。
_RETRACTION = re.compile(
    r'^[，,；;。]\s*(?:但是?|然而|不过|其实)?[，,\s]*'
    r'(?:(?:这|该|上述)(?:种?(?:说法|理解|观点|结论))?(?:并)?(?:是?错误|有误|不成立|不正确|不对)'
    r'|(?:前|后)一条(?:并)?(?:无|没有|未规定)(?:上述|此项|该|这种)?(?:规定|例外)|并非如此)'
)


def consistency_feedback(answer: str, stripped: bool, texts: dict[str, str]) -> str:
    """仅对可定位的断句和与实际引用矛盾的共同例外要求重写。"""
    plain = answer.replace('**', '')
    if stripped and _BROKEN.search(plain):
        return '引用残缺。删去悬空条号及其无依据的分句，改用完整短句逐项回答，句末单独引用已有条文。'
    if stage() == 'all' and len(texts) > 1:
        for match in _SHARED.finditer(plain):
            count, exception = match.groups()
            if len(texts) != '零一二三四五六'.index(count.replace('两', '二')):
                continue
            if _RETRACTION.match(plain[match.end():]) or re.search(r'并非|不能说|并不意味着', plain[max(0, match.start()-6):match.start()]):
                continue
            supported = [exception.replace('或者', '或') in body.replace('或者', '或') for body in texts.values()]
            if any(supported) and not all(supported):
                return f'请逐条核实“{exception}”这一例外，仅在原文明示的分项中说明。同步修订首句，保留各项依据。'
        if (re.search(r'[，,；;](?:均|都)有例外(?:情形)?[。！]', plain)
                and re.search(r'(?:该|本|后一)条(?:文(?:本)?)?(?:未|没有)(?:列出|规定|明示)例外', plain)):
            return '总述与分项对有无例外说法不一致。请仅按各自所引原文说明例外，同步修改总述。'
    return ''


_DUTY = re.compile(r'(?:应当|必须|须)在([\u4e00-\u9fff]{1,10}?)((?:每一?|逐)([页份件张])(?:上)?(?:均|都)?(签名|签字|盖章))')
_FORM = re.compile(r'形式(?:上|要件|条件|要求)?(?:已经|已|全部|均|完全)?(?:符合|满足|合规|完备|齐备|有效)|'
                   r'(?:符合|满足)(?:这一|上述|该|其|全部|法定|相关)?形式(?:要求|条件|要件)')


_QUALIFIED = re.compile(r'若|如果|假设|假如|只有|假定|可能|不|未|尚|是否|能否|待确认|需核实|则|应当|必须')
_ATTRIBUTED = re.compile(r'本案|据[你您]|[你您](?:的|所)?(?:提供|陈述|描述|说|述)')
_RESIDUAL = re.compile(r'形式(?:要件|条件)?上?(?:是|该[\u4e00-\u9fff]{1,8})?有效|'
                       r'(?:符合|满足)(?:该条|该条件|[^，。；]{1,18}的形式要求)')


def _qualified_conclusion(before: str, document: str) -> bool:
    if _QUALIFIED.search(before):
        return True
    # 条件后件可省略主语，也可重提同一文书。
    premise, _, subject = before.replace('**', '').replace(',', '，').rpartition('，')
    subject = re.sub(r'(?:就|才|即|可以)$', '', subject.strip())
    return premise.endswith(('时', '的', '情况下')) and (not subject or subject.endswith(document))


def _scoped_action(unit: str, verb: str) -> re.Pattern:
    # 只有显式范围词后可插入动作主体，避免把总页数当成签名覆盖范围。
    scope = rf'(?:每一?|逐|各|全部|所有){unit}上?'
    actor = r'(?:各方|双方|[\u4e00-\u9fff]{1,8}人)'
    return re.compile(rf'(?:{scope}(?:{actor}?[都均皆])?|{unit}上?[都均皆])'
                      r'(?:已经|已|有|亲笔|分别)*' + verb)


def _scope_conflict(answer, scoped, verb, document):
    # 归因可在逗号两侧，待确认或否定则只限定对应的动作。
    for sentence in re.split(r'[。！？；\n]', answer.replace('**', '')):
        attributed = _ATTRIBUTED.search(sentence)
        for match in scoped.finditer(sentence):
            before, after = sentence[:match.start()], sentence[match.end():]
            local = re.split(r'[，,]', before)[-1]
            if (_QUALIFIED.search(local) or re.search(r'若|如果|假设|假如|只有', before)
                    or re.match(r'[^，,。；]{0,16}(?:时|的|情况下)[，,]', after)):
                continue
            if attributed or re.search(r'已|各方|双方', local) or re.search(r'已|了|过|各方|双方', match[0]):
                return True
        for clause in re.split(r'[，,](?:因此|故|但|然而)', sentence):
            for match in _RESIDUAL.finditer(clause):
                before = clause[:match.start()]
                if _qualified_conclusion(before, document):
                    continue
                if '形式' in match[0] or re.search(verb, before):
                    return True
    return False


def qualify_scope(question: str, answer: str, texts: dict[str, str]) -> tuple[str, str]:
    """题面有动作、缺范围且引用明确限定范围时，返回限定稿或定向重写意见。"""
    facts = re.sub(r'\s+', '', question or '')
    if not re.search(r'签|盖', facts) or re.search(r'更正|假如|假设|如果|未|没|仅|只在', facts):
        return '', ''
    for key, body in texts.items():
        for document, scope, unit, action in _DUTY.findall(body):
            kind = re.match(r'([\u4e00-\u9fff]{1,5})' + document + '应当', body)
            if document not in facts or (kind and kind[1] + document not in facts.replace('的', '')):
                continue
            verb = r'签[了过]?[名字]' if action.startswith('签') else r'盖[了过]?章'
            if not re.search(r'(?:已经|已|均|都)' + verb + '|' + action[0] + '[了过]' + ('[名字]' if action.startswith('签') else '章'), facts):
                continue
            scoped = _scoped_action(unit, verb)
            if scoped.search(facts) or re.search(rf'(?:末|最后一|首){unit}上?(?:已)?' + verb, facts):
                continue
            sentences = re.split(r'(?<=[。！？；\n])', answer)
            for i, sentence in enumerate(sentences):
                match = _FORM.search(sentence)
                if not match or not (document in sentence or re.search(verb, sentence)):
                    continue
                before, after = sentence[:match.start()], sentence[match.end():]
                if (_qualified_conclusion(before, document)
                        or re.search(r'取决于|前提是|还要看|[？?]', after)):
                    continue
                phrase = match[0]
                if phrase.endswith(('符合', '满足')):
                    standalone = re.match(r'[*\s]*(?:[，。、；]|$)', after)
                    replacement = '形式要件尚待核实' if standalone else '还需核实是否' + phrase[-2:]
                else:
                    replacement = '尚不足以认定形式合规' if not phrase.startswith('形式') else '形式是否合规仍待核实'
                sentences[i] = before + replacement + after
            revised = ''.join(sentences)
            if _scope_conflict(revised, scoped, verb, document):
                return '', f'条文要求“{scope}”，用户只说明了{action}。请撤回对范围的推定，询问缺口并给出条件判断。'
            if revised != answer:
                note = f'请确认是否满足“{scope}”的要求。仅说明已{action}，还不能确认这一范围。<ref id="{key}"/>'
                return note + '\n\n' + revised, ''
    return '', ''
