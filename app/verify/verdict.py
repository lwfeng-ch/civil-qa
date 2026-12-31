"""确定性验收判定树（五步）。

提交答案不是终点：每一次 submit_answer 都要经过同一棵判定树，
通过才允许对外输出；不通过则以「验收反馈」消息回注对话，模型下一轮修正重交。
重试耗尽仍不合格 -> 放弃作答，输出降级话术（宁不答，不编造）。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from ..config import VerifyConfig
from ..retrieval.hybrid import Retriever
from .anchor import extract_refs, run_anchor
from .chain import NORMATIVE_TERMS, is_conclusion_sentence
from .chain import run_chain
from .chain import switch_on as chain_switch_on
from .support import evaluate_support
from .support import observe_only_on as support_observe_on
from .support import switch_on as support_switch_on

#: 超限打回的合并引用指引开关（M5，默认关）。开启时 too_many_refs feedback
#: 在既有「删 N 条 + 三条删除规则」基础上追加合并引用指引段
#: （同一要件合并、背景条文优先删、预算余量提示）。关闭时文案逐位不变。
REF_OVERLOAD_GUIDANCE_ENV = "CIVIL_QA_REF_OVERLOAD_GUIDANCE"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def ref_overload_guidance_on(env=None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(REF_OVERLOAD_GUIDANCE_ENV, "")).strip().lower() in _TRUTHY


#: 合并引用指引段（spec 5.5.1 规则 2：收敛引导——给模型可执行的削减路径）。
_REF_OVERLOAD_GUIDANCE = (
    "\n合并引用指引（在删除规则之外，优先做合并而不是删除）："
    "① **同一要件的多个条文合并为一条引用**——例如「第577条与第578条同属违约责任」"
    "可写为一条「《民法典》第577、578条」，在引用标注里算一条；"
    "② **仅作背景的条文优先删除**——不直接支撑结论句的背景性引用是削减首选；"
    "③ **预算余量提示**——当前上限 {cap} 条，删除 {excess} 条后仍有余量，"
    "无需过度削减；合并后若总数已在限内，停止删减，保持论证完整。"
)

NO_ANSWER_PATTERNS = [
    r"无法(?:回答|确定|提供|判断)",
    r"没有(?:找到|检索到|相关)",
    r"未(?:找到|检索到|能检索)",
    r"暂无(?:相关|明确)",
    r"不在(?:检索)?范围",
    r"超出(?:了)?(?:现有)?(?:语料|资料|知识)",
]

SMALLTALK_PATTERNS = [
    # 必须整句匹配：早期版本用 `^(你好|您好)` 前缀匹配，「您好，房东不退押金怎么办」
    # 会被判成寒暄，直接走 smalltalk_exempt 免检放行——等于给实质法律问题发了一张
    # 无条件通行证。宁可漏判寒暄，也不能把实质问题当寒暄。
    r"^(你好|您好|hi|hello|在吗|哈喽)(呀|啊|哈)?[\s，。！？!?~～…]*$",
    r"^(你是谁|你叫什么|介绍一下你|你能做什么|你怎么用|怎么用)[\s，。！？!?~～…]*$",
    r"^(谢谢|谢谢你|感谢|再见|拜拜)[\s，。！？!?~～…]*$",
]

SCOPE_BLOCK_PATTERNS = [
    (r"(刑事|刑法|判刑|判几年|判多少年|量刑|犯罪|坐牢|取保候审|拘留|逮捕|盗窃罪|诈骗罪|故意伤害|强奸|贩毒|醉驾|酒驾)", "刑事法律问题"),
    (r"(起诉状|上诉状|代理词|辩护词|怎么写诉状)", "法律文书代写"),
    (r"(帮我打官司|怎么打赢|胜诉率|法官会怎么判|判决结果)", "诉讼策略与结果预测"),
    (r"(离婚协议帮我写|遗嘱帮我写|合同帮我写)", "法律文书代写"),
]

DISCLAIMER = "以上内容基于公开法条自动检索生成，仅供参考，不构成法律意见；具体个案请咨询执业律师。"


@dataclass
class Citation:
    article_id: str
    law: str
    article_no: int
    article_no_cn: str
    snippet: str
    context: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.article_id,
            "law": self.law,
            "article_no": self.article_no,
            "article_no_cn": self.article_no_cn,
            "snippet": self.snippet,
            "context": self.context,
        }


@dataclass
class VerdictResult:
    status: str  # pass | retry | give_up
    answer: str = ""
    feedback: str = ""
    citations: list[Citation] = field(default_factory=list)
    stripped: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    step: str = ""
    #: 三层核验（P0-3）的诊断项。**默认空**：开关关时不写入任何内容，
    #: 因此既有的判定、追踪日志与重试路径逐位等于改动前。
    chain: list[str] = field(default_factory=list)
    #: 数值锚定未通过的具体数值清单（P-3 取证通道）。
    #:
    #: 为什么必须落这一项（2026-12-13）：此前 `checks` 只有 `number_anchor_failed`
    #: 一个布尔标记，**具体是哪个数值判缺失完全没有记录**，导致「究竟是题面数字被惩罚、
    #: 还是首轮答案里真编了数值」无法从产物复算——本轮只能回 trace 的 `decision`
    #: 事件取首轮答案才查出根因。默认空列表：不触发该检查时 `to_dict` 与改动前等价。
    missing_numbers: list[str] = field(default_factory=list)
    #: 支撑判据（S1/S2）的完整判定（P-6 阶段一留痕）。
    #:
    #: 默认空 dict：两个开关都关时 `to_dict` 与改动前等价。留痕模式下它会带出
    #: `threshold / claims_total / claims_with_citation / findings`，是「标定误报率」
    #: 的唯一数据来源——此前这些信息只存在于打回路径的 `feedback` 文本里。
    support_report: dict = field(default_factory=dict)
    fact_number_count: int = 0
    source_number_count: int = 0
    money_number_count: int = 0
    omitted_basis: list[str] = field(default_factory=list)
    issue_review: dict = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.status == "pass"


def is_smalltalk(text: str) -> bool:
    t = (text or "").strip()
    return any(re.search(p, t) for p in SMALLTALK_PATTERNS)


# ---------------- 「自称无答案」的语义判据 ----------------
#
# 为什么**全文正则匹配**是错的（2026-12-13 实测，T51 类 give_up 的真因）：
# 旧实现是 `any(re.search(p, text) for p in NO_ANSWER_PATTERNS)`，等价于
# 「文本里只要出现『未找到 / 无法确定』就当这份答案在拒答」。而法律文本里
# 这两个词几乎总是在描述**案件事实的条件分支**，于是真值表整体判反
# （旧实现对下面 5 条**全部**返回 True，前 4 条都是正常法律表述）：
#   ① 如果物业未找到具体抛物人，根据《民法典》第1254条，可能加害的建筑物
#      使用人应当给予补偿。                                       应为 False
#   ② 若对方未找到遗嘱原件，应提供其他证据证明遗嘱内容。           应为 False
#   ③ 若你未找到书面合同，可通过转账记录证明租赁关系。             应为 False
#   ④ 由于未找到明确约定，按照民法典第510条确定。                  应为 False
#   ⑤ 经检索，现行语料中未找到可直接支撑该问题的条文，本系统不对此作答。 True
#
# 后果链（T51 实测轨迹 `logs/eval20/traces.eval20-g2.jsonl`，session
# 5ea15da32801）：模型第 1 轮答出约 940 字正确内容（引第 942/1254 条），其中
# 只有「若…无法确定具体侵权人」「若…无法查明」这类**条件句**命中正则 ->
# `no_answer` 打回 -> 模型逐字重交 -> `repeated_answer` 门控收口 -> give_up。
# 也就是说：打回的唯一依据，是答案正确描述了法条的适用条件。
#
# 全量轨迹复核（`logs/**/*.jsonl`，157 条被 push 回 no_answer 的提交）：
# 长度 > 120 字的 131 条、带条号引用的 124 条，全部是实质作答；去重后真正
# 属于拒答的短形态只有两种（13 字「抱歉，我无法回答这个问题。」、18 字
# 「现有语料中未找到可支撑该问题的条文。」）。所以判据必须从「词是否出现」
# 升级为「这句话是否真的在声称无答案」，分四步：
#   ① **语料自指**：分句主语是本系统的检索行为（语料/本系统/条文库…）时，
#      它声称的就是「库里没有」，与长度无关；
#   ② **分句判定 + 条件句豁免**：拒答是对**语料**的断言，条件句是对**案件**的
#      假设，两者的分界几乎总在逗号处（「若对方未找到遗嘱原件，应提供其他
#      证据证明遗嘱内容」）。故先按逗号/分号切分句，再判该分句是否带
#      若/如果/假如/倘若/一旦/由于… 或句末「…的」「…时」；
#   ③ **自指拒答**：道歉起头，或「我/本系统」直接作拒答动词的主语；
#   ④ **弱歧义族收口**：「未找到」这类含糊说法必须同时满足 —— 短（≤120 字）、
#      无任何条文引用、无规范性法律论断（应当/可以/承担/赔偿…），且只认
#      首句或结论句（复用 `chain.is_conclusion_sentence`，不新造一套判据）。
#
# 性质（守卫 `tests/test_no_answer_claim_semantic.py` 钉住）：新判据的 True
# 集合是旧判据 True 集合的**真子集** —— 每条 True 路径都以命中旧正则为前提，
# 因此本改动只会撤销误判，不会新造一个「声称无答案」的指控。
#
# 开关与默认值（与仓库「实验性改动默认关」惯例的差异及理由）：纯实验性逻辑
# 应当默认关；但本改动修的是**误判**而不是新增能力 —— 默认关等于把有轨迹证据
# 的缺陷留在默认路径上（T51 一类题必然 give_up）。故**默认开**，用
# `CIVIL_QA_NO_ANSWER_SEMANTIC=0` 退回全文正则供历史跑批复现；关闭态行为
# 逐位等于改动前（同上守卫文件的 `test_off_is_bit_identical_to_legacy`）。
NO_ANSWER_SEMANTIC_ENV = "CIVIL_QA_NO_ANSWER_SEMANTIC"
_FALSEY = frozenset({"0", "false", "no", "off"})

#: 拒答答案的长度上限（strip 后字符数）。真拒答形态稳定且短（实测去重后只有
#: 13/18 字两种）；带论证的答案再长也不会「只声称无答案」。
NO_ANSWER_MAX_CHARS = 120

#: 语料自指标记。只用于**放宽范围限定**（第 ⑤ 步）：命中它说明这句话在谈
#: 「库里有什么」，即使出现在答案中段也可以认；但它本身不足以判 True ——
#: 实测反例「订金在现有检索语料中没有直接的法律条文依据，不能自动适用定金
#: 罚则」是一条 606 字的实体作答（讲的是订金与定金的区别），提到「语料」
#: 不等于声称无答案。故语料自指仍须过短/无引用/无规范性论断三道收口。
_CORPUS_SELF_REF = ("语料", "知识库", "数据库", "条文库", "法条库")

#: 系统自指标记。与「拒答动作」或「库内对象」同分句出现时**不受长度约束**：
#: 声称「本系统不对此作答」「现行语料中未找到」是出口声明，不是论证内容。
_SYSTEM_SELF_REF = ("本系统", "本助手", "本问答")

#: 库内对象（条文/依据/语料…）。与系统自指同现才算强信号。
_CORPUS_OBJECTS = ("条文", "法条", "依据", "语料", "资料")

#: 「以回答/作答为宾语」的拒绝：法律答案不会对当事人说「无法回答」，
#: 除非主语是第三人（「若开发商无法回答质询」，由条件句豁免覆盖）。
_ANSWER_REFUSAL_RE = re.compile(
    r"(?:无法|不能|不予|拒绝|难以)(?:为你|为您|对此|对该|就此)?(?:回答|作答)|不作答"
)
#: 直接以道歉起头 = 助手自述（主语被省略的拒绝）。
_APOLOGY_RE = re.compile(r"^[\s，,。！？!?]*(?:很|十分|非常)?(?:抱歉|对不起|不好意思)")
#: 分句内紧邻拒答动词之前的自指主语（「我无法回答」「本系统不对此作答」）。
_SELF_SUBJECT_RE = re.compile(r"(?:我|我们|本系统|本助手|本问答)[^，,。；;：:]{0,6}$")

#: 条件/假设语气。只在**分句**内判定：整句判定会让
#: 「由于检索不足，本系统无法回答」被前一分句的「由于」整体误豁免。
_CONDITION_HEAD_RE = re.compile(
    r"若(?!干)|如果|假如|假设|倘若|一旦|由于|系因|因为|万一|设若|只要|只有|即使|尽管|虽然|至于"
    r"|在[^，,。；;]{0,15}?(?:时|情况下|情形下|前提下|过程中)"
)
#: 句末/句中条件标记：「未找到具体侵权人**的**」「检索不到**时**」，
#: 以及不带逗号的「…时**应由**…补偿」这种「时 + 情态」写法。
_CONDITION_TAIL_RE = re.compile(
    r"的$|的话|情况下|情形下|前提下|时$|时(?:应当|应|可由|由|可以|需|须|则|，|,)"
)
_NO_ANSWER_HIT_RE = re.compile("|".join(f"(?:{p})" for p in NO_ANSWER_PATTERNS))
_CLAUSE_SPLIT_RE = re.compile(r"[，,；;：:]")
_SENT_SPLIT_RE = re.compile(r"(?<=[。；！？\n])")


def no_answer_semantic_on(env=None) -> bool:
    """语义判据是否启用。未设 / 真值 -> 启用；只有**显式假值**才退回全文正则。"""
    src = os.environ if env is None else env
    return str(src.get(NO_ANSWER_SEMANTIC_ENV, "")).strip().lower() not in _FALSEY


def _clauses(sentence: str) -> list[tuple[int, int]]:
    """按逗号/分号/冒号切分句，返回 [(start, end)]（空分句丢弃）。"""
    spans: list[tuple[int, int]] = []
    start = 0
    for m in _CLAUSE_SPLIT_RE.finditer(sentence):
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(sentence)))
    return [(a, b) for a, b in spans if b > a]


def _conditional_in_clause(clause: str, offset: int) -> bool:
    """命中点所在分句是否处于假设语气（描述案件条件，而非声称语料无答案）。"""
    if _CONDITION_HEAD_RE.search(clause[:offset]):
        return True
    return bool(_CONDITION_TAIL_RE.search(clause[offset:]))


def _has_citation(text: str) -> bool:
    """文本层面是否出现任何条文引用（`<ref/>` 标签式或「《X法》第N条」式）。

    用途：弱歧义族（「未找到」）的收口判据 —— 一条答案只要引了条文，它的主张
    就是「该条如何规定」，不可能是「库里什么都没有」。这里只看文本形态、不看
    是否在证据池内：悬空/编造的引用要由 ④ 锚定检验单独打回，不该让它顺带把
    「实质作答」误判成拒答。
    """
    return "<ref" in text or bool(extract_refs(text))


def _semantic_no_answer_claim(answer: str) -> bool:
    """语义判据：这份答案是否在声称「语料/本系统给不出答案」。"""
    body = (answer or "").strip()
    if not body:
        return False
    sentences = [s for s in _SENT_SPLIT_RE.split(body) if s.strip()]
    weak: list[int] = []
    for idx, sent in enumerate(sentences):
        for c_start, c_end in _clauses(sent):
            clause = sent[c_start:c_end]
            for m in _NO_ANSWER_HIT_RE.finditer(clause):
                # ① 系统自指：本系统 + 拒答动作/库内对象，与长度无关
                #    （give_up 模板「经检索，现行语料…中未找到…条文」整段即拒答）。
                #    单独出现「本系统」不算：反例「本系统认为未找到具体侵权人时应…」
                #    是在陈述规则，不是声称无答案。
                if any(t in clause for t in _SYSTEM_SELF_REF) and (
                    _ANSWER_REFUSAL_RE.search(clause)
                    or any(t in clause for t in _CORPUS_OBJECTS)
                ):
                    return True
                # ② 条件豁免：该分句是案件条件分支，不是对语料的断言。
                if _conditional_in_clause(clause, m.start()):
                    continue
                # ③ 自指拒答：道歉起头，或「我/本系统」直接作拒答动词的主语。
                if _APOLOGY_RE.search(sent) or (
                    _ANSWER_REFUSAL_RE.search(m.group())
                    and _SELF_SUBJECT_RE.search(clause[: m.start()])
                ):
                    return True
                weak.append(idx)
    if not weak:
        return False
    # ④ 弱歧义族收口：三条同时满足才可能是拒答 ——
    #    短、无条文引用、无规范性论断。
    if len(body) > NO_ANSWER_MAX_CHARS:
        return False
    if _has_citation(body):
        return False
    if any(t in body for t in NORMATIVE_TERMS):
        return False
    # ⑤ 范围限定：只认首句或结论句，不让「未找到」在正文中段漫游命中；
    #    例外是命中句明确谈到了语料/知识库（「订金在现有检索语料中没有条文」）
    #    —— 那是在对库作断言，位置不限，但仍须先过 ④ 的三道收口。
    corpus_scoped = any(any(t in sentences[i] for t in _CORPUS_SELF_REF) for i in weak)
    return corpus_scoped or any(i == 0 or is_conclusion_sentence(sentences[i]) for i in weak)


def is_no_answer_claim(text: str) -> bool:
    """答案是否在声称「无答案」。

    默认（`CIVIL_QA_NO_ANSWER_SEMANTIC` 未显式设假）走语义判据，理由与真值表
    见本函数上方的决策记录；显式设 `0/false/no/off` 时逐位退回旧的全文正则，
    供历史跑批复现与反事实对照。
    """
    if no_answer_semantic_on():
        return _semantic_no_answer_claim(text)
    return any(re.search(p, text) for p in NO_ANSWER_PATTERNS)


def out_of_scope(question: str) -> str | None:
    for pattern, label in SCOPE_BLOCK_PATTERNS:
        if re.search(pattern, question):
            return label
    return None


#: 数值打回反馈拆分开关（P0-1）—— **负结论，永久默认关**。
#:
#: 实验（2026-12-13，预注册 `docs/preregister/ab-number-feedback-split-2026-12-13.json`）：
#: 把「请核对…**或删除无出处的数值**」拆成「来自用户陈述的必须保留 / 未在题面出现的才删」，
#: 期望阻止模型删掉题面数字（缺陷实测 3/20 题，重试后数字全变空）。
#:
#: **结果：5 条预注册判据全部未达标，判 negative。**
#:   number_preserved_rate 0.33（阈值 0.66）／completion 2/3（阈值 1.0，T01 掉到 give_up）
#:   ／gold_hit 7→5（降 2）／token 比 1.590（阈值 1.15）／`number_anchor_failed` 3→10 次
#:
#: **机制（决定性）**：新文案让模型**保留**了数字，但判据并未放松——
#: 保留后的「6000元」仍不在任何被引条文里，于是**反复打回直到 `retry_exhausted` → give_up**。
#: 即这是一个**两难**：保留数字 → 无限打回；删掉数字 → 一次通过但丢信息。
#: 文案只改变了诱导方向，**没有解决判据的不可满足性**。
#:
#: 更关键的是：当时 `CIVIL_QA_NUMBER_QUESTION_EXEMPT`（题面豁免）也救不了 T01/T58 ——
#: 题面写「13岁」「6000块」，`extract_numbers` 抽不出数字，豁免条件「题面存在同值数字」
#: 不成立（详见 `tests/_tmp/explain_p0_1_negative.py` 的复算）。2026-12-15 已补单位表，
#: 但默认仍关豁免，需组合开关验证。
#: 故真正的修法是 P0-2（扩 `NUM_RE` 单位表加「岁」「块」「万」）**且**豁免开关同开，
#: 两者缺一不可。本开关保留代码与测试作为负结论证据，**永不转正**。
NUMBER_FEEDBACK_SPLIT_ENV = "CIVIL_QA_NUMBER_FEEDBACK_SPLIT"


def number_feedback_split_on(env=None) -> bool:
    """数值反馈拆分开关是否打开。默认关，只认显式真值字符串。"""
    if env is None:
        import os

        env = os.environ
    return str(env.get(NUMBER_FEEDBACK_SPLIT_ENV, "")).strip().lower() in _TRUTHY


def _from_user_statement(num: str, question: str) -> bool:
    """这个数值是否出现在用户题面里。

    为什么用**数字字面量**匹配而不是 `extract_numbers`（关键设计决定）：
    `NUM_RE` 的单位表没有「岁」「块」，题面「13岁」「6000块」用 `extract_numbers`
    抽出来是空列表——若按量纲比对，T01/T58 会恒判「不来自题面」，本修复对它们
    完全失效（而它们正是缺陷的主要发生地）。故这里只取数值部分的阿拉伯数字，
    在题面原文里做字面量比对：题面含「13」即认为「13周岁」来自用户陈述。
    """
    m = re.match(r"(\d+(?:\.\d+)?)", str(num or ""))
    if not m:
        return False
    return m.group(1) in (question or "")


def _number_anchor_feedback(nums: str, missing: list[str], question: str) -> str:
    """构造 `number_anchor_failed` 的打回反馈。

    ⚠️ 拆分文案是**负结论**（见 `NUMBER_FEEDBACK_SPLIT_ENV` 注释）：5 条预注册判据
    全部未达标，其中 T01 因反复打回直接掉到 give_up。默认关；
    本函数保留拆分分支仅为「负结论可复算」，**不得转正**。
    开关关时返回与改动前**逐字相同**的文案。
    """
    if not number_feedback_split_on():
        return (
            f"［验收反馈］以下数值在被引条文中找不到出处：{nums}。"
            "请核对金额、期限、比例是否与条文原文一致，或删除无出处的数值。"
        )
    from_user = [n for n in missing if _from_user_statement(n, question)]
    hidden = [n for n in missing if n not in from_user]
    parts = [f"［验收反馈］以下数值在被引条文中找不到出处：{nums}。"]
    if from_user:
        parts.append(
            "其中 **"
            + "、".join(from_user)
            + "** 出现在用户提问里，属于用户陈述的事实，不是你的编造——"
            "**必须保留**，用「你所述 " + "、".join(from_user) + "」这类表述即可，不要删除。"
        )
    if hidden:
        parts.append(
            "其余 **"
            + "、".join(hidden)
            + "** 未在题面出现，请核对是否与被引条文原文一致；"
            "确无出处且非用户陈述的，才应删除或改正。"
        )
    parts.append("**不要为了通过校验而删掉用户提供的事实数字。**")
    return "".join(parts)


#: 剥离引用后「失去右操作数」的连接词：它右侧紧跟标点或已到句末。
#:
#: 实测依据（P-4，2026-12-13，`reports/diag20/g3.json` 的 T71 原文）：
#:   原句「…根据《著作权法》第39条**和**《著作权法》第53条，未经表演者许可…」
#:   剥掉悬空的「第53条」后原实现留下「第39条**和，**未经表演者许可」——
#:   连接词「和」失去了被连接的条文，与标点相接。
#:   另一个同族形态是「根据**和**《著作权法》第53条」（被删条文在左侧）。
#:
#: 为什么不用「一律删掉 和/与/及/以及/、」：那会吃掉正文里的正常并列
#: （「甲方和乙方」「甲、乙双方」）。这里只在**已经不再连接任何条文**时清理，
#: 两条正则分别对应「丢右操作数」与「丢左操作数」，对正文并列关系不匹配。
_DANGLING_RIGHT_RE = re.compile(r"(?:以及|和|与|及|、)\s*(?=[，。；、]|$)")
#: 剥离引用后「失去左操作数」的连接词：左侧紧跟介词收尾（据/照/依）或标点，
#: 右侧紧跟条文写法（《法名》或「第N条」）。正常正文里的并列不会同时满足两侧。
_DANGLING_LEFT_RE = re.compile(r"(?<=[据照依，。；、])(?:以及|和|与|及|、)\s*(?=《|第)")
#: 清理连接词后可能出现的连续标点（如「，、」），保留后一个。
_DOUBLE_PUNCT_RE = re.compile(r"[，、]+(?=[，。；、])")

#: 剥离引用后留下的**空标签式引用**：`<ref id=""/>`。
#:
#: 为什么必须有这一条（2026-12-15 实测复现）：`_strip_refs` 做的是字符串替换，
#: 而 `raws` 里既有正文写法 `《民法典》第577条`，也有标签里的 id
#: `《民法典》#第577条`。当后者的原文出现在 `<ref id="…"/>` 的**属性值**里时，
#: 替换会把属性值打成空串，留下一个 `id=""` 的残标签：
#:     输入：`法院可能不予支持（<ref id="《民法典》#第1165条"/>）。`
#:     输出：`法院可能不予支持（<ref id=""/>）。`
#: 前端 `renderAnswer` 把它渲染成 `[《民法典》#]` 按钮（条号为空）或裸 `()`，
#: 于是「通过核验」的答案里出现可见破洞——这比剥离本身更伤可信度。
#: 空 id 的 ref 标签没有任何信息量（它指向不了任何条），**一律删除**是安全的：
#: 有 id 的标签一个字都不动。
_EMPTY_REF_TAG_RE = re.compile(r'<ref\s+id\s*=\s*"\s*"\s*/?>')
#: 同一行内被引用删除后**成对变空**的括号，连同括号一起删（否则留下 `（）`）。
_EMPTY_PAREN_RE = re.compile(r"[（(]\s*[）)]")
#: 括号内**只剩尾随标点**：`（诉讼时效三年，）`。
#:
#: 实测（2026-12-15 Web 端验收）：引用被剥离后，括号里常常剩下一个悬挂的逗号——
#: `……请求返还押金及利息（诉讼时效三年，<ref id="…"/>）。` → `（诉讼时效三年，）`。
#: 括号不空，所以 `_EMPTY_PAREN_RE` 救不到；用户看到的是「通过核验」的答案里
#: 一个语法破洞。只删「紧贴右括号的顿号/逗号/分号」，括号里的正文一个字不动。
_TRAILING_PUNCT_IN_PAREN_RE = re.compile(r"[，、；]\s*(?=[）)])")


def _strip_refs(answer: str, raws: list[str]) -> str:
    """剥离悬空引用原文，并清理因此产生的悬空连接词与连续标点。

    P-4（2026-12-13）：原实现只有 `text.replace(raw, "")` + 空格压缩，
    会把「A和B」删成「A和，」这类用户可见语法硬伤。本函数只做**文本收尾**：
    不改变 citations（引用集合由 `report.ok` 决定），不影响任何验收判定，
    `dangling_stripped:N` 的计数口径也不变（N 仍是 `len(raws)`）。
    """
    out = answer
    for raw in raws:
        out = out.replace(raw, "")
    # 顺序有讲究：先修「属性被打空」的残标签，再清空括号，最后清标点。
    # 反过来的话，空括号清理会先命中 `（<ref id=""/>）` 之外的位置而漏掉本行。
    out = _EMPTY_REF_TAG_RE.sub("", out)
    out = _EMPTY_PAREN_RE.sub("", out)
    out = _TRAILING_PUNCT_IN_PAREN_RE.sub("", out)
    out = _DANGLING_RIGHT_RE.sub("", out)
    out = _DANGLING_LEFT_RE.sub("", out)
    out = _DOUBLE_PUNCT_RE.sub("", out)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


_REF_TAG_ONLY_RE = re.compile(r'<ref\s+id="[^"]*"\s*/?>')


def strip_ref_tags(text: str) -> str:
    """剥离标签式引用，保留正文「《民法典》第N条」文本写法。

    用途：多轮回填。取证（reports/diagnose-multi-turns-2026-11-07.md §四）：
    第 1 轮答案的 <ref/> 标签进入第 2 轮上下文后，模型模仿/续写时更容易
    输出非法 JSON（multi 5/5 题第 2 轮全 degraded）。第 2 轮只需知道
    「上轮答了什么」，不需要引用标记；前端引用列表来自结构化 citations 字段，
    不受影响。
    """
    return _REF_TAG_ONLY_RE.sub("", text or "")


class Verifier:
    def __init__(self, retriever: Retriever, cfg: VerifyConfig) -> None:
        self.retriever = retriever
        self.cfg = cfg

    def verify(
        self,
        answer: str,
        evidence_ids: set[str],
        ever_searched: bool,
        question: str = "",
    ) -> VerdictResult:
        result = self._verify_quality(answer, evidence_ids, ever_searched, question)
        if not result.passed:
            return result

        from .. import consultation

        facts, plan = consultation.enabled("facts"), consultation.enabled("plan")
        trial = consultation.trial_enabled()
        if not trial and not (result.citations and (facts or plan)):
            return result

        # 金额重拟、范围限定均可能换稿，只审核最后返回的正文与展示引文。
        if trial:
            from .legal_rules import catalog, matches_source

            managed = {rule.source_id: rule for rule in catalog(trial=True)}
        cited = {}
        for citation in result.citations:
            key = citation.article_id
            article = self.retriever.get(key)
            if (key in evidence_ids and article is not None and article.id == key
                    and getattr(article, "status", None) == "现行有效" and article.text.strip()):
                if trial and key in managed and not matches_source(managed[key], article):
                    continue
                cited[key] = article
        turns = consultation.user_turns(question)
        feedback = ""
        if facts and result.citations:
            from .consultation_facts import review_facts

            step = "consultation_facts"
            feedback = review_facts(turns, result.answer, cited)
        if plan and result.citations and not feedback:
            from .consultation_plan import review_plan

            step = "consultation_plan"
            feedback = review_plan(turns, result.answer, cited, len(result.citations))
        if trial and not feedback:
            from .legal_rule_trial import review_trial

            step = "legal_rules"
            feedback = review_trial(turns, result.answer, cited)
            # 同稿只删掉局部错引时，不能让另一句的正确引文替它背书。
            if not feedback and result.stripped and _strip_refs(answer, result.stripped).strip() == result.answer:
                feedback = review_trial(turns, answer, cited)
        if feedback:
            result.step = step
            result.checks.append(step)
            result.status = "retry"
            result.feedback = "［验收反馈］" + feedback
        return result

    def _verify_quality(
        self, answer: str, evidence_ids: set[str], ever_searched: bool, question: str
    ) -> VerdictResult:
        result = self._verify_once(answer, evidence_ids, ever_searched, question)
        from ..answer_quality import STAGES, stage

        if result.passed and result.citations and stage() in ("facts", "all"):
            from ..answer_quality import consistency_feedback, qualify_scope

            # 只看最终实际引用的现行正文。候选改写不沿用原稿的通过判定。
            texts = {}
            for citation in result.citations:
                key = citation.article_id
                article = self.retriever.get(key)
                if article is not None and article.id == key and getattr(article, "status", None) == "现行有效":
                    texts[key] = article.text
            feedback = consistency_feedback(result.answer, bool(result.stripped), texts)
            if not feedback:
                qualified, feedback = qualify_scope(question, result.answer, texts)
                if qualified:
                    return self._verify_once(qualified, evidence_ids, ever_searched, question)
            if feedback:
                result.status = "retry"
                result.step = "consistency"
                result.checks.append("consistency_repair")
                result.feedback = "［验收反馈］" + feedback
                return result
        if not ever_searched or "amount_unverified" not in result.checks:
            return result

        from .amount import CAP, PENALTY, deposit_draft

        # 仅对有有效引用的金额退稿另拟一份，零引用补救和其他失败出口保持原样。
        if stage() not in STAGES[2:] or not {CAP, PENALTY} <= evidence_ids:
            return result
        texts = {}
        for key in (CAP, PENALTY):
            article = self.retriever.get(key)
            if article is None or article.id != key or article.status != "现行有效":
                return result
            texts[key] = article.text
        draft = deposit_draft(question, texts)
        if not draft:
            return result
        # 只重提一次，不能沿用退稿的锚定结果，也不能在新稿未通过时回填旧稿。
        return self._verify_once(draft, evidence_ids, ever_searched, question)

    def _verify_once(
        self, answer: str, evidence_ids: set[str], ever_searched: bool, question: str
    ) -> VerdictResult:
        res = VerdictResult(status="retry", answer=answer)
        # 三层核验需要「剥离悬空引用之前」的原文：只有原文在，才能区分
        # 「改了结论」（正当修法）与「只删引用、结论一字未动」（掩盖错误）。
        original_answer = answer

        # ① 空回答拦截
        if not (answer or "").strip():
            res.step = "empty"
            res.feedback = "［验收反馈］答案为空。请给出实质回答，或明确声明无法回答并说明已检索的范围。"
            res.checks.append("empty_answer")
            return res

        # ② 无答案审查：声明「无答案」必须与事实一致
        if is_no_answer_claim(answer):
            res.step = "no_answer"
            res.checks.append("no_answer_claim")
            if not ever_searched:
                res.feedback = (
                    "［验收反馈］你尚未执行任何检索就声称无法回答。"
                    "本系统要求先提交检索计划并实际检索，再判断库内是否存在依据。"
                )
                return res
            if not evidence_ids:
                res.status = "give_up"
                res.answer = (
                    "经检索，现行语料（《民法典》及已收录单行法）中未找到可直接支撑该问题的条文。"
                    "为避免给出无依据的回答，本系统不对此问题作答。建议补充事实细节，或咨询执业律师。"
                )
                res.checks.append("legitimate_refusal")
                return res
            res.feedback = (
                f"［验收反馈］证据池中已有 {len(evidence_ids)} 条检索结果，不能直接声称无答案。"
                "请基于已检索条文作答；若确实不相关，请说明不相关的理由。"
            )
            return res

        # ③ 直答豁免：寒暄类且从未检索，不强制挂引用
        if is_smalltalk(question) and not ever_searched and not evidence_ids:
            res.status = "pass"
            res.step = "smalltalk"
            res.checks.append("smalltalk_exempt")
            res.answer = answer.strip()
            return res

        # ④ 锚定检验
        report = run_anchor(
            answer,
            self.retriever,
            evidence_ids,
            number_anchor=self.cfg.number_anchor,
            question=question,
        )
        # `refs:N` 是**信息项**，不是门控：N = len(report.checks)，即本轮抽到的全部
        # RefCheck（`anchor.run_anchor` 对每条 Ref 都 append 一个，含悬空与编造）；
        # 门控数的是 report.ok，二者不是同一个量。实测 eval-2688-transport 的 T85
        # 出现 `refs:7` 且**无** `too_many_refs`（`dangling_stripped:1`、citations=4）；
        # `tests/test_refs_semantics.py` 有合成断言「6 条 ok + 1 条悬空 → refs:7 且 pass」。
        # 真正的超限打回写的是下方门控的 `too_many_refs:N`，两者不可混用。
        res.checks.append(f"refs:{len(report.checks)}")
        res.fact_number_count = report.fact_number_count
        res.source_number_count = report.source_number_count
        res.money_number_count = report.money_number_count

        if report.blocking:
            res.step = "anchor_blocking"
            msgs = [c.message for c in report.blocking]
            res.feedback = "［验收反馈］引用未通过条文号锚定：\n" + "\n".join(f"- {m}" for m in msgs)
            res.feedback += "\n请只引用证据池中真实存在的现行有效条文，修正后重新提交。"
            res.checks.append("anchor_blocking")
            return res

        if report.dangling:
            raws = [c.ref.raw for c in report.dangling]
            res.stripped.extend(raws)
            res.checks.append(f"dangling_stripped:{len(raws)}")
            if not report.ok:
                res.step = "all_dangling"
                res.feedback = (
                    "［验收反馈］答案中的全部引用都不在证据池中（悬空引用）。"
                    "请先检索到对应条文，再引用；不得凭记忆标注条号。"
                )
                return res
            answer = _strip_refs(answer, raws)
            res.answer = answer

        from ..answer_quality import enabled as quality_enabled
        if report.money_error:
            res.step = "number_anchor"
            res.feedback = report.money_error
            res.missing_numbers = list(report.missing_numbers)
            res.checks.extend(["amount_unverified", "number_anchor_failed"])
            return res
        amount_check = self.cfg.number_anchor and quality_enabled() and "定金" in (question or "")
        if amount_check and not report.ok and report.missing_numbers:
            from .amount import is_deposit_request
            if is_deposit_request(question):
                # 保留原数字阻断，同时让引擎看见零引用，补引后仍需重走完整核验。
                res.step = "no_citation"
                res.missing_numbers = list(report.missing_numbers)
                res.checks.extend(["no_citation", "number_anchor_failed"])
                res.feedback = "［验收反馈］请补充池内定金上限和返还规则的引用，保留可核算式后重新提交。"
                return res
        if report.ok and amount_check:
            from .amount import CAP, PENALTY, verify_amount
            from .anchor import check_numbers

            cited = {chk.ref.id for chk in report.ok if chk.ref.id}
            texts = {
                key: article.text for key in (cited | {CAP, PENALTY}) & evidence_ids
                if (article := self.retriever.get(key)) is not None
            }
            proof = verify_amount(question, answer, texts, cited)
            if proof is not None:
                residual, error = proof
                if error:
                    res.step = "number_anchor"
                    res.checks.append("amount_unverified")
                    if report.missing_numbers:
                        res.missing_numbers = list(report.missing_numbers)
                        res.checks.append("number_anchor_failed")
                    res.feedback = "［验收反馈］" + error
                    return res
                report.missing_numbers = check_numbers(
                    residual, [texts[k] for k in cited if k in texts], question=question
                )

        if report.missing_numbers:
            res.step = "number_anchor"
            nums = "、".join(report.missing_numbers)
            # P-3 取证通道：把具体数值落进结果对象（trace 会带出），
            # 使「哪些数值被判无出处」可复算。只增字段，不改判定。
            res.missing_numbers = list(report.missing_numbers)
            res.feedback = _number_anchor_feedback(nums, report.missing_numbers, question)
            res.checks.append("number_anchor_failed")
            return res

        # 引用数量门控：引用的功能是支撑论证步骤，不是标注相关范围。
        # 实测中模型会把同一章的条文整段列出（问诉讼时效期间，把 188—197 全引一遍），
        # 这类「罗列式引用」提示词约束不住，必须由确定性规则拦一次。
        #
        # 阈值取 6 而非 5：实测打回后模型稳定收敛在 6 条附近，5 会导致它反复改不动而放弃。
        #
        # 2026-11-07 全量实测补充：`too_many_refs` 共打回 23 次，引数分布为
        # 「7 条 21 次 / 8 条 1 次 / 9 条 1 次」——**模型稳定收敛在 7 条**，而阈值是 6。
        # 15 道触发该门控的题里 13 道最终改对，2 道卡死（T45 连续 4 次交 7 条）。
        # 卡死的原因不是模型不肯删，而是旧反馈只说「请合并分点」——
        # 模型不知道该删哪一条。故反馈改为**给出确定性的删除目标**：
        # 明确要求「删到 N 条」，并把当前条号全列出来。
        #
        # 2026-11-16 修（R-14，有轨迹证据）：门控必须按**不同法条条数**计数，
        # 不能数「引用写法出现次数」。
        #
        # 取证（A9/A10 单题串行探针，v10 + 四开关 + JSON_MODE，prompt_fingerprint=8eae43e2）：
        # A9 rerun2 两次 `refs:7 + too_many_refs:7`；A10 run3 出现 `refs:10 +
        # too_many_refs:9`，此后**连续两轮稳定停在 9 条**，最终 answer_repeated。
        # 关键：`CIVIL_QA_REF_BUDGET=1` 在这批探针里一直开着却仍超限 —— 因为
        # `refbudget` 只删 `<ref id="…"/>` 标签，管不到正文写法「《民法典》第577条」。
        #
        # 根因：`anchor.run_anchor()` 对 `extract_refs()` 抽到的每一条写法逐条 append
        # 进 `report.ok`，**不去重**；`extract_refs()` 同时识别严格式与标签式，于是同一条
        # 法条「正文写一次 + 标签打一次」计 2 条。提示词写的是「一条答案最多引 6 条」
        # （6 条**不同法条**），门控数的却是写法出现次数 —— 两个量不同源，模型无论怎么删
        # 标签都降不下来，形成「删→补→删」的原地打转。
        #
        # 修法：按 `ref.id`（法名+条号）保序去重后再比上限。`refs:N` 作为信息项保持原样
        # （它记录全部写法，§3.4 已定案）；编造条号（blocking）与悬空（dangling）都在本段
        # 之前分流，不受影响；同一法条被引多次本身也不该算「罗列式引用」。
        from .. import consultation

        plan = consultation.enabled("plan")
        if self.cfg.max_refs or plan:
            seen_ids: set[str] = set()
            distinct = []
            for chk in report.ok:
                key = chk.ref.id or chk.ref.raw
                if key in seen_ids:
                    continue
                seen_ids.add(key)
                distinct.append(chk)
        else:
            distinct = list(report.ok)

        if plan:
            from .consultation_plan import capacity, lost_support

            # 引擎依赖 too_many_refs:N 统计连续超限，剥离引文不能覆盖该诊断。
            limit = capacity(self.cfg)
            if len(distinct) > limit:
                res.step = "too_many_refs" if self.cfg.max_refs and len(distinct) > self.cfg.max_refs else "citation_display"
                res.checks.append(f"{res.step}:{len(distinct)}")
                res.feedback = (
                    f"［验收反馈］当前引用 {len(distinct)} 条，可展示上限 {limit} 条。"
                    "请合并重复依据，同时收窄主张与引用，不得只删标注。保留决定性例外，说明未覆盖项并引导拆问。"
                )
                return res
            if res.stripped and lost_support(original_answer, res.stripped):
                res.step = "consultation_plan"
                res.checks.append(res.step)
                res.feedback = "［验收反馈］主张依赖的引文被剥离。请补齐有效依据或一并收窄主张。"
                return res

        if self.cfg.max_refs and len(distinct) > self.cfg.max_refs:
            over = [c.ref.raw for c in distinct]
            excess = len(over) - self.cfg.max_refs
            res.step = "too_many_refs"
            res.checks.append(f"too_many_refs:{len(over)}")
            res.feedback = (
                f"［验收反馈］当前引用 {len(over)} 条，上限 {self.cfg.max_refs} 条，"
                f"**必须删掉 {excess} 条**才能通过。当前引用为："
                + "、".join(over[:12])
                + "。\n删除规则（按顺序执行，删够即停）："
                "① 同一要件的多个层面已合并成一段的，只保留该段对应的一条；"
                "② 仅作背景说明、未直接支撑某句论断的，删除；"
                "③ 只问一个规则时，只保留规定该规则的那一条。"
                "\n**注意：删的是引用，不是论证内容。答案正文的论证必须保持完整，只是减少引用标注数量。**"
            )
            # M5（任务 5.1）：合并引用指引（默认关）。开启时追加削减路径
            # （预算余量 + 合并指引）；`refs:N` 信息项语义不变、
            # max_refs=6 单一配置源不触碰（不扩容守卫）。
            if ref_overload_guidance_on():
                res.feedback += _REF_OVERLOAD_GUIDANCE.format(
                    cap=self.cfg.max_refs, excess=excess
                )
            return res

        # ⑤ 引用组装
        citations: list[Citation] = []
        seen: set[str] = set()
        for chk in report.ok:
            cid = chk.ref.id
            if not cid or cid in seen:
                continue
            art = self.retriever.get(cid)
            if art is None:
                continue
            seen.add(cid)
            citations.append(
                Citation(
                    article_id=art.id,
                    law=art.law,
                    article_no=art.article_no,
                    article_no_cn=art.article_no_cn,
                    snippet=art.text[:160].replace("\n", " "),
                    context=art.context_label(),
                )
            )
            if len(citations) >= self.cfg.max_citations:
                break

        if not citations:
            # 零引用不能算合格：本系统的前提是「答案的每一条法律论断都可机器核验」。
            # 原实现只记一个 no_citation 检查项就放行，等于让「不检索、不引用」的
            # 实质答案拿到通过——这是验收层最大的自相矛盾。
            res.step = "no_citation"
            res.checks.append("no_citation")
            res.feedback = (
                "［验收反馈］答案没有给出任何可核验的条文引用。"
                '请为每条规范性论断补上 <ref id="《民法典》#第N条"/>，'
                "且只能引用本轮证据池中已出现的条文。"
            )
            return res

        # ⑥ 三层引用核验（P0-3：存在性 / 适用性 / 论证一致性）
        # **默认关**：开关关时本段整体不执行，checks 与 answer 与改动前逐位相同
        # （反事实守卫 `tests/test_citation_chain.py::test_hook_off_is_bitwise_unchanged`；
        #  实测该守卫需同时中和本分支与 `chain.run_chain` 内层 `if not on` 才会变红，
        #  单独删本分支时内层仍返回空报告，测试不会红——见该测试文件 docstring 的实测记录。）
        #
        # 三段式处置，刻意**没有**「整份作废」这一支：
        #   repair  -> 保留 citations，只给定向反馈，返回 retry；
        #   partial -> 不发打回，仅记 chain 诊断，按 pass 输出（部分回答）。
        if chain_switch_on():
            report = run_chain(
                question=question,
                answer=answer,
                citations=citations,
                retriever=self.retriever,
                stripped=res.stripped,
                answer_before_strip=original_answer,
            )
            res.chain = list(report.checks)
            if report.verdict == "repair":
                res.status = "retry"
                res.step = "chain_repair"
                res.feedback = report.feedback
                res.citations = citations
                res.answer = (res.answer or answer).strip()
                # 诊断必须同时登记进 checks，否则引擎会把这次打回看成「没有原因」。
                #
                # 实测取证（2026-11-16，T46 三次串行单题探针，v10 + 四开关 + JSON_MODE，
                # prompt_fingerprint=8eae43e2 / 4179 字符）：两次 give_up 的 verify 序列都是
                # attempt1/2/3 只写 refs:4 / refs:5，没有任何 chain:* —— 而链上明明算出了
                # chain:repair 与定向反馈，只是写进了 res.chain。
                # 引擎侧 engine.repeat_is_unrecoverable() 只读 verdict.checks：
                # refs:N 是信息项被忽略 → 集合为空 → 判「已无任何可执行修复方向」→
                # 走 repeated_answer 提前收口（113 字符模板），把定向反馈整段丢掉。
                # 结论：这不是模型不会改口，是验收层打回时没登记原因（沉默打回）。
                # 只登记 repair 一支：partial 走的是 pass 路径，登记会改动既有指标口径。
                res.checks.extend(report.checks)
                return res
            if report.verdict == "partial":
                res.step = "chain_partial"

        # ⑦ 支撑判据（S1/S2，**默认关**）：补上「引用是否支撑这句话」这一项。
        #
        # 为什么需要（2026-11-24 真实 Verifier 探针，见
        # `reports/诊断-校验层为何拦不住答非所问-2026-11-24.md`）：
        #   探针 B（引池内第 11/58 条 + 空泛元话术） -> pass, chain:ok
        #   探针 D（帮工受伤却引第 1199 条教育机构）  -> pass, chain:partial
        #   探针 E（正确引第 1192 条帮工责任）        -> pass, chain:partial
        # D 与 E 同结论说明既有判据对语义对错零判别力。本段只增加一条可核验的
        # 「论断 vs 被引条文正文」覆盖率判据，取值与阈值标定见 `app/verify/support.py`。
        #
        # 边界：开关关时本段整体不执行，`checks`/`answer`/`status` 与改动前逐位相同
        # （守卫 `tests/test_support_gate.py` 钉住关闭态零判定）。
        # P-6 阶段一（2026-12-13）：新增 observe-only 通道。
        # 原实现只有「开关一开就门控」一种形态，代码里没有留痕分支，而
        # 观测层也没有 support 的入口（`grep support app/observe/ app/loop/trace.py` = 0）。
        # 执行计划要求先标定误报率再决定是否门控，故补本分支：
        #   - `CIVIL_QA_SUPPORT_OBSERVE=1`：只把判定写进 `checks`/`support_report`，不改 status；
        #   - `CIVIL_QA_SUPPORT_GATE=1`：维持历史语义（打回）；
        #   - 两者同开：**留痕优先**，不改 status（更保守）。
        if support_switch_on() or support_observe_on():
            srep = evaluate_support(answer, self.retriever.get)
            # 留痕字段始终写入（关闭时为空 dict ⇒ to_dict 与改动前等价）。
            if srep.observed or srep.enabled:
                res.support_report = srep.to_dict()
            if srep.observed:
                # 诊断项在两种模式下都追加，便于统计「若门控会拦哪些题」。
                res.checks.append("support:observed")
                res.checks.extend(f"support:{f.reason}" for f in srep.findings)
            if srep.flagged:
                res.status = "retry"
                res.step = "support_gate"
                res.checks.append("support:flagged")
                res.citations = citations
                detail = "\n".join(
                    f"- 覆盖率 {f.coverage:.2f}（阈值 {srep.threshold:.2f}）：{f.claim[:70]}"
                    f" -> 引用 {'、'.join(f.citations) or '（无）'}"
                    for f in srep.findings[:3]
                )
                res.feedback = (
                    "［验收反馈］以下论断未能被其所引条文支撑：\n"
                    f"{detail}\n"
                    "请为每条论断改引真正规定该规则的条文，或删掉该论断；"
                    "不得只删引用而保留结论。"
                )
                return res

        res.status = "pass"
        if res.step != "chain_partial":
            res.step = "pass"
        res.answer = (res.answer or answer).strip()
        res.citations = citations
        return res
