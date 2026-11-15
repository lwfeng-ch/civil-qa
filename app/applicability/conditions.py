"""条文适用条件：按词表在**真实条文正文**里字面命中。

为什么不维护「第1199条要求无民事行为能力人」这样的条件表：那等于把法律判断
固化成元数据，而任务明确要求「不得未经核验就批量生成法律结论性元数据」。
按正文命中至少满足一个可检验性质——**返回值永远是入参字符串的子串集合**，
正文没提的主体不会被判成「要求该主体」；语料更新后条件自动跟着变。

词表只收**名词性身份与场景**，不收「应当 / 可以 / 不得」这类模态词：模态词
不是适用条件，把它们当条件会把几乎所有条文都判成「条件不足」。
"""
from __future__ import annotations

#: 行为能力档位词。这是本实现里唯一允许推出「不适用」的依据：行为能力是年龄
#: 的全函数（《民法典》第17/19/20 条，出处见 tests 的接地断言），其余主体/场景
#: 词缺失一律记 unknown，不判冲突。
CAPACITY_TERMS: tuple[str, ...] = (
    "无民事行为能力人",
    "限制民事行为能力人",
    "完全民事行为能力人",
)

#: 主体身份词：在条文中出现即构成主体限定。
SUBJECT_TERMS: tuple[str, ...] = (
    "用人单位",
    "劳动者",
    "经营者",
    "消费者",
    "监护人",
    "被监护人",
    "出卖人",
    "买受人",
    "借款人",
    "贷款人",
    "保险人",
    "投保人",
    "被保险人",
    "受益人",
    "合伙人",
    "有限合伙人",
    "普通合伙人",
    "股东",
    "董事",
    "监事",
    "高级管理人员",
    "清算组",
    "管理人",
    "债权人",
    "债务人",
    "保证人",
    "出租人",
    "承租人",
    "业主",
    "物业服务人",
    "医疗机构",
    "网络服务提供者",
    "个人信息处理者",
    "教育机构",
    "自然人",
    "法人",
    "非法人组织",
)

#: 场景词：在条文中出现即构成场景限定。
SCENE_TERMS: tuple[str, ...] = (
    "幼儿园",
    "学校",
    "经营场所",
    "公共场所",
    "教育机构",
    "道路",
    "机动车",
    "网络",
    "劳动合同",
    "消费",
    "个人信息",
    "著作权",
    "破产",
)


def capacity_terms_in(text: str) -> tuple[str, ...]:
    """正文里字面出现的行为能力档位词（保序、去重）。"""
    return tuple(t for t in CAPACITY_TERMS if t in (text or ""))


def subject_terms_in(text: str) -> tuple[str, ...]:
    return tuple(t for t in SUBJECT_TERMS if t in (text or ""))


def scene_terms_in(text: str) -> tuple[str, ...]:
    return tuple(t for t in SCENE_TERMS if t in (text or ""))


def conditions_of_text(text: str) -> frozenset[str]:
    """条文正文里字面出现的主体/场景条件（不含行为能力档位词）。

    这是「不得虚构法条内容」在代码层的形式化：结果永远可被
    ``all(c in text for c in result)`` 验证。
    """
    return frozenset(subject_terms_in(text)) | frozenset(scene_terms_in(text))


#: 构成要件词：条文把责任成立系于一个**能在题面核实**的外部事实。
#:
#: 当前只收「第三人」一个词。理由：它可逐字核对，且不会被「应当/可以」这类
#: 模态词污染。以第三人侵权为要件的条文（如第1201条），在题面未指明加害人
#: 是否机构以外的第三人时，**不可能**被判成直接适用——这正是需要的方向。
#: 词表刻意保持极小：每加一个词就多一次未经核验的法律判断，宁可少收。
ELEMENT_TERMS: tuple[str, ...] = ("第三人",)


def element_terms_in(text: str) -> tuple[str, ...]:
    return tuple(t for t in ELEMENT_TERMS if t in (text or ""))


#: 指引 / 定义性条文的确定性标记。这类条文本身不直接裁判，只把适用引向别处，
#: 故条件命中时给「辅助依据」而不是「直接适用」。
REFERENCE_MARKERS: tuple[str, ...] = (
    "依照本法",
    "依照前条",
    "本法所称",
    "参照适用",
    "依照其规定",
    "依照法律",
)


def is_reference_article(text: str) -> bool:
    return any(m in (text or "") for m in REFERENCE_MARKERS)
