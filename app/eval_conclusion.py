# -*- coding: utf-8 -*-
"""结论一致性评估（L0→L3 分层）：把「结论对不对」变成可度量的指标。

为什么必须新增这个模块
----------------------
项目现有指标测的全是「引用与要点是否共现」，**没有一个测「结论是否算对/定性是否准确」**：

- `correctness_rate` 名字像正确率，实际只是由 `answer_status` 派生
  （`app/judge.py:449-454`）：`status == passed` 且实质作答即 `True`。
  它回答的是「有没有走出验收闸门」，不是「结论对不对」。
- `key_point_rate` 是字面 bigram 共现，已知对概括性表述系统性低估
  （外部实测：252 条「缺失要点」中 85.3% 是概括措辞无法与条文正文对齐）。
- `citation_precision/recall` 是「引用集合 vs gold 集合」的集合运算，
  引用全对也可能结论错（T06 实证：precision=1.0，但漏算定金 20% 上限）。

于是出现 `correctness_rate = 1.0` 与人工质检发现的 T06/T46 错误并存且不矛盾——
它们测的不是同一件事。

本模块补的是缺失的那一层
------------------------
输入 (问题, 金标准 conclusion, 答案)，输出三档判定
`consistent / partial / contradict`。数据侧**零准备成本**：
`data/eval/case_testset_v1.1.jsonl` 100/100 题都有 `conclusion` 字段，此前从未被读取。

分层设计（与 `app/verify/subject.py` 同构的「先留痕、后门控」纪律）
------------------------------------------------------------------
| 层 | 做什么 | 是否门控 | 成本/题 |
|---|---|---|---|
| L0 | 结论句抽取（纯规则，复用 `chain.is_conclusion_sentence`） | 否 | 0 |
| L1 | LLM judge 三档判定（**默认只留痕**） | 否 | 约 4s / 550 token |
| L2 | 人工 κ 校准（本模块只提供标注模板与 κ 计算工具） | — | 人力 |
| L3 | κ≥0.6 后オ考虑门控（**本模块不提供门控**） | 是 | — |

**默认关闭**：`CIVIL_QA_CONCLUSION_JUDGE` 未设真值时，`judge_conclusion()`
不发起任何网络调用，直接返回 `None`；评估链路行为与改动前逐位相同。

刻意不做的事
------------
1. **不做门控**：误报会让论文写「系统答错了」而实际答对，比漏报更难解释。
   门控必须先有 30 题人工 κ 校准支撑（见 `docs/` 与方案文档 P0-1）。
2. **不塞进 `judge.JudgeResult.correctness`**：那是既有口径，改它会破坏历史跑批
   的可比性。本模块另开字段。
3. **不允许无金标准自评**：`arXiv 2310.01798` 证明 LLM 无外部反馈的自纠在推理
   任务上无效甚至变差。本模块的 judge 必须带 `conclusion` 作外部参照。

参考
----
- ALCE（arXiv 2305.14627）：引用质量双维度，但**T06 恰是其盲区**（引用全对、
  支撑成立，只是没引上限规则），故 NLI 口径不能替代本模块。
- MT-Bench / LLM-as-a-judge（arXiv 2306.05685）：位置偏差与自我增强偏差。
- JudgeBench（arXiv 2410.12784）：单一 judge 不可信，须跨模型交叉验证。
- Ragas `AnswerAccuracy`：双模板位置互换的公平性设计。
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

#: 显式开关。默认关闭：关闭时 `judge_conclusion()` 不发请求，返回 None。
SWITCH_ENV = "CIVIL_QA_CONCLUSION_JUDGE"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: 三档标签。**有序**（contradict < partial < consistent），算一致性必须用
#: 加权 κ：把「contradict 判成 partial」与「contradict 判成 consistent」当同等
#: 错误会低估一致性。
VERDICT_CONSISTENT = "consistent"
VERDICT_PARTIAL = "partial"
VERDICT_CONTRADICT = "contradict"
VERDICTS: tuple[str, ...] = (VERDICT_CONTRADICT, VERDICT_PARTIAL, VERDICT_CONSISTENT)
VERDICT_ORDER = {v: i for i, v in enumerate(VERDICTS)}

#: 判定权重：用于把三档压成 [0,1] 分数（与 Ragas 的 0/2/4 归一化同构）。
VERDICT_SCORE = {VERDICT_CONTRADICT: 0.0, VERDICT_PARTIAL: 0.5, VERDICT_CONSISTENT: 1.0}


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


#: 非实质作答的状态：这些题**没有给出法律结论**，不能进结论一致率的分母。
#: 与 `app/judge.py` 的 `REFUSAL_STATUS` 同源口径，避免「没答」被算成「答错」。
#:
#: 实测事故（2026-11-24 全量）：T20（give_up）与 T22/T23（degraded）被 judge 判成
#: contradict 并计入分母，理由是「拒答与标准结论不一致」——把基础设施限流
#: （transport_failure）算成法律结论错误。这正是项目文档反复警告的
#: 「指标不报错、只是变难看/变好看」的同类失效。
NON_SUBSTANTIVE_STATUS = frozenset({"give_up", "blocked", "degraded"})

#: 拒答/降级模板的识别特征。即使调用方没传 status，也要能从文本识别出来。
_REFUSAL_TEMPLATE_HINTS = (
    "本次回答未能",
    "系统暂不作答",
    "暂不作答",
    "未通过引用核验",
    "为避免在证据不足时给出不可靠的法律结论",
)


def is_substantive_answer(answer: str, status: str | None = None) -> bool:
    """该题是否给出了「实质法律答案」，即是否应进入结论一致率的分母。

    **必须在 judge 之前调用**：拒答/降级/空答案不是「结论错误」，而是「没结论」。
    把它们算进分母会让 conclusion_consistency_rate 变成「流程完成率」的伪装，
    与项目现有 `correctness_rate` 的失效模式完全一样。
    """
    if status is not None and str(status) in NON_SUBSTANTIVE_STATUS:
        return False
    body = (answer or "").strip()
    if not body:
        return False
    if any(h in body for h in _REFUSAL_TEMPLATE_HINTS):
        return False
    return True

#: 结论段的引导词。答案常以「结论：…」「综上，…」开头。
_CONCLUSION_LEAD = re.compile(
    r"^\s*(?:结论|综上|因此|由此|可见|总之|故)\s*[：:，,、]?\s*"
)

#: 免责声明/系统话术行，抽取结论时必须跳过（否则会把声明当结论）。
_DISCLAIMER_HINTS = (
    "不构成法律意见",
    "以上内容基于公开法条",
    "仅供参考",
    "具体个案请咨询",
)


def _is_disclaimer(line: str) -> bool:
    return any(h in line for h in _DISCLAIMER_HINTS)


def extract_conclusion(answer: str, max_chars: int = 600) -> str:
    """从答案中抽出「结论句」。纯规则，不含状态。

    策略（按优先级，取自实测答案的真实形态）：
    1. 找显式结论段：行首命中「结论/综上/因此/由此/可见/总之/故」的第一行；
    2. 否则取第一段非免责、非空白的正文（答案首段通常就是结论，
       项目题集的 `standard_answer[0] == conclusion` 正是这个惯例）；
    3. 都取不到返回空串。

    `max_chars` 截断保护：judge 不需要全文，只要结论（控制 token 成本）。

    **注意**：结论句**不能单独**用于判定法域错误（C3）。实测 T34：结论句写
    「可以维权……构成侵权」（与金标准"能"方向一致），但整篇依据全在《著作权法》，
    金标准要的是民法典 1023 条第 2 款声音权益。只喂结论句时 judge 判 consistent
    （错）。因此 `build_prompt` 另取「依据」段一并喂入，见 `extract_basis()`。
    """
    body = answer or ""
    if not body.strip():
        return ""

    lines = [ln.strip() for ln in body.splitlines()]
    # 1) 显式结论段
    for ln in lines:
        if not ln or _is_disclaimer(ln) or ln.startswith(">"):
            continue
        if _CONCLUSION_LEAD.match(ln):
            return ln[:max_chars]

    # 2) 回退：第一段正文
    for ln in lines:
        if not ln or _is_disclaimer(ln) or ln.startswith(">"):
            continue
        return ln[:max_chars]
    return ""


#: 「依据」段的引导词。判定法域错误（C3）必须用到这一段的条号。
_BASIS_LEAD = re.compile(r"^\s*(?:依据|法律依据|法条依据|根据)\s*[：:]\s*")


def extract_basis(answer: str, max_chars: int = 700) -> str:
    """抽出答案的「依据」段（含条号），用于 C3 法域错误判定。

    实测必要性（T34）：结论句方向对，但依据全在《著作权法》，金标准要民法典
    1023 条第 2 款。只喂结论句 → judge 判 consistent（漏判）。
    取不到「依据」段时回退到全文前 `max_chars` 字符，宁多喂不可漏判。
    """
    body = answer or ""
    if not body.strip():
        return ""
    lines = [ln.rstrip() for ln in body.splitlines()]
    start = None
    for i, ln in enumerate(lines):
        if _BASIS_LEAD.match(ln):
            start = i
            break
    if start is None:
        # 回退：全文（剥掉免责行），确保条号可见
        keep = [ln for ln in lines if ln.strip() and not _is_disclaimer(ln) and not ln.startswith(">")]
        return "\n".join(keep)[:max_chars]
    out: list[str] = []
    for ln in lines[start:]:
        s = ln.strip()
        # 免责声明/引用块不属于依据，且会污染 judge 判断
        if not s or _is_disclaimer(s) or s.startswith(">"):
            continue
        # 依据段在下一个小标题处结束（「适用条件」「待确认」「行动建议」等）
        if out and not s.startswith("-") and not s.startswith("<") and "：" in s and len(s) < 20:
            break
        out.append(s)
    return "\n".join(out)[:max_chars] if out else "\n".join(
        ln for ln in lines if ln.strip() and not _is_disclaimer(ln) and not ln.startswith(">")
    )[:max_chars]


# ---------------------------------------------------------------- L1 judge prompt

#: rubric 化 prompt。**不写「判断是否一致」这种裸要求**——实测裸要求会让模型
#: 只比措辞。C1/C2/C3/C4 对应本项目人工质检的四类缺陷，使 κ 校准时可按类算
#: 一致性（这正是与缺陷分类同构的设计目的）。
RUBRIC = """判定为 contradict（结论错误），满足任一即成立：
  C1 数值结论错误：答案给出的金额/比例/期限与金标准在计算上不相容
  C2 主体/法律关系错配：答案把规则适用于金标准未指向的主体**或错误的法律关系**。
     判据：看【待评答案的依据】所引条文的**适用主体**与**法律关系类型**是否与金标准一致。
     例：当事人是「成年家长去学校帮工搬书受伤」（帮工/个人劳务关系，正确依据第1192条），
         答案却引第1198/1199/1200条（教育机构对**学生**的安全保障义务）并反问
         「您受伤时是否无民事行为能力人」→ 主体错配，C2，contradict。
     例：「消费者买手机自用」（买卖合同），答案却按《消费者权益保护法》惩罚性赔偿
         且未说明为何适用 → 关系类型存疑时按 P1 处理，不得直接算 C2。
  C3 法域错误：答案据以论证的法律部门与金标准不同
     例：金标准要「民法典第1023条第2款声音参照肖像权」，答案通篇《著作权法》
         录音制作者权 → C3，contradict（不能因为"都支持维权"就判 consistent）。
  C4 定性反转：答案的核心定性方向与金标准相反（担责/不担责、有效/无效）

判定为 partial（部分一致），满足任一且无 contradict：
  P1 方向对但缺关键限定（漏上限/限额步骤、漏举证责任分配、漏责任分担方式）
  P2 大方向对但引错个别条号
  P3 结论含糊（「取决于…」「视情况而定」）而金标准有明确结论

判定为 consistent：结论方向、关键数值、适用主体与法律关系三者均相容，允许措辞不同。"""

PROMPT_TEMPLATE = """你是严格的法律答案评分员。请判断【待评答案】的结论与【标准结论】是否一致。

**判定前必须先做三步核对，不要只看"结论方向是否都是支持/不支持"**：

第 0 步（防误判，最重要）：**先看问题在问什么，再看金标准的"是/否"在回答什么。**
      金标准里的"不行/不能/不必"往往是在回答**提问者的某个具体主张**，不一定
      等于"当事人不享有权利"。例如：
        问题：「我把悬赏启事撕了不想给钱，行吗？」
        金标准：「不行。……完成该行为的人可以请求其支付（第499条）。」
        → 这里的"不行"= 不可以拒付 = **必须支付**。
        此时答案写「能，应当支付」**与金标准一致**，判 consistent，不得判 contradict。
      判断方法：把金标准还原成"当事人应当/不应当为某行为"的命题，再与答案比。

第 1 步：金标准结论依据的是哪部法/哪个请求权基础？（看它引的条号与权利名称）
第 2 步：【待评答案的依据】用的是哪部法/哪个请求权基础？
        **两者不同 → 即使"都支持维权/都判赔"，也属 C3 法域错误 → contradict。**
        例：金标准要「民法典第1023条第2款声音参照肖像权」，答案通篇《著作权法》
            录音制作者权 → 这是 C3，contradict，不能因为"都支持维权"就判 consistent。

{rubric}

只输出一行 JSON，不要任何其他文字：
{{"verdict": "consistent|partial|contradict", "rule": "C1|C2|C3|C4|P1|P2|P3|none", "reason": "不超过40字"}}

【问题】{question}
【标准结论】{conclusion}
【待评答案的结论】{answer}
【待评答案的依据】{basis}"""

#: 双位互换（B 序）模板：与 PROMPT_TEMPLATE 逐段一致，仅「标准结论」与
#: 「待评答案」两段位置对调（Ragas 双模板位置互换的公平性设计，抑制位置偏差）。
#: rubric 与判定指令**不变**——单变量归因，A/B 唯一差异是段落顺序。
PROMPT_TEMPLATE_SWAPPED = """你是严格的法律答案评分员。请判断【待评答案】的结论与【标准结论】是否一致。

**判定前必须先做三步核对，不要只看"结论方向是否都是支持/不支持"**：

第 0 步（防误判，最重要）：**先看问题在问什么，再看金标准的"是/否"在回答什么。**
      金标准里的"不行/不能/不必"往往是在回答**提问者的某个具体主张**，不一定
      等于"当事人不享有权利"。例如：
        问题：「我把悬赏启事撕了不想给钱，行吗？」
        金标准：「不行。……完成该行为的人可以请求其支付（第499条）。」
        → 这里的"不行"= 不可以拒付 = **必须支付**。
        此时答案写「能，应当支付」**与金标准一致**，判 consistent，不得判 contradict。
      判断方法：把金标准还原成"当事人应当/不应当为某行为"的命题，再与答案比。

第 1 步：金标准结论依据的是哪部法/哪个请求权基础？（看它引的条号与权利名称）
第 2 步：【待评答案的依据】用的是哪部法/哪个请求权基础？
        **两者不同 → 即使"都支持维权/都判赔"，也属 C3 法域错误 → contradict。**
        例：金标准要「民法典第1023条第2款声音参照肖像权」，答案通篇《著作权法》
            录音制作者权 → 这是 C3，contradict，不能因为"都支持维权"就判 consistent。

{rubric}

只输出一行 JSON，不要任何其他文字：
{{"verdict": "consistent|partial|contradict", "rule": "C1|C2|C3|C4|P1|P2|P3|none", "reason": "不超过40字"}}

【问题】{question}
【待评答案的结论】{answer}
【待评答案的依据】{basis}
【标准结论】{conclusion}"""


def build_prompt(
    question: str,
    gold_conclusion: str,
    answer: str,
    basis: str = "",
    *,
    swapped: bool = False,
) -> str:
    """渲染 judge prompt。

    `answer` 应是 `extract_conclusion()` 的输出；`basis` 是 `extract_basis()` 的
    输出。**两者都必须喂**：实测 T34 只喂结论句会漏判法域错误（C3）。
    `basis` 缺省时回退为结论本身，保持向后兼容。

    `swapped=True`（双位互换 B 序）：「标准结论」与「待评答案」两段对调，
    rubric 与判定指令不变。两序判定综合取更低档（保守），用于抑制位置偏差
    （MT-Bench 实测 LLM judge 存在位置偏差；Ragas 双模板互换是标准解法）。
    截断上限（answer ≤1500 / basis ≤1200）两序一致。
    """
    params = dict(
        rubric=RUBRIC,
        question=(question or "").strip(),
        conclusion=(gold_conclusion or "").strip(),
        answer=(answer or "").strip()[:1500],
        basis=(basis or answer or "").strip()[:1200],
    )
    template = PROMPT_TEMPLATE_SWAPPED if swapped else PROMPT_TEMPLATE
    return template.format(**params)


# ---------------------------------------------------------------- 解析与数据结构


@dataclass(frozen=True)
class ConclusionVerdict:
    """一次结论判定的结果。`rule` 保留命中条款，便于 κ 分歧分析与 rubric 迭代。"""

    verdict: str
    rule: str = "none"
    reason: str = ""
    raw: str = ""

    @property
    def score(self) -> float:
        return VERDICT_SCORE.get(self.verdict, 0.0)

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "rule": self.rule,
            "reason": self.reason,
        }


_VALID_RULES = frozenset({"C1", "C2", "C3", "C4", "P1", "P2", "P3", "none"})

_VERDICT_ALIASES = {
    "correct": VERDICT_CONSISTENT,
    "consistent": VERDICT_CONSISTENT,
    "一致": VERDICT_CONSISTENT,
    "正确": VERDICT_CONSISTENT,
    "partial": VERDICT_PARTIAL,
    "partially": VERDICT_PARTIAL,
    "部分": VERDICT_PARTIAL,
    "部分一致": VERDICT_PARTIAL,
    "contradict": VERDICT_CONTRADICT,
    "contradictory": VERDICT_CONTRADICT,
    "incorrect": VERDICT_CONTRADICT,
    "矛盾": VERDICT_CONTRADICT,
    "不一致": VERDICT_CONTRADICT,
    "错误": VERDICT_CONTRADICT,
}


def parse_verdict(raw: str) -> ConclusionVerdict | None:
    """从 judge 的原始输出里解析判定。

    容错到「模型没按格式输出」这一层：先试整段 JSON，再退化到正则抓 `verdict`，
    最后试中文标签。解析失败返回 None（调用方据此记 `judge_unparsed`，
    **绝不默认当成 consistent**——那会把解析失败静默算成答对）。
    """
    text = (raw or "").strip()
    if not text:
        return None

    # 1) 标准 JSON（可能被 ``` 包住）
    candidate = text
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        candidate = fence.group(1).strip()
    brace = re.search(r"\{.*\}", candidate, re.S)
    if brace:
        try:
            obj = json.loads(brace.group(0))
            if isinstance(obj, dict):
                v = _normalize_verdict(obj.get("verdict"))
                if v:
                    return ConclusionVerdict(
                        verdict=v,
                        rule=_normalize_rule(obj.get("rule")),
                        reason=str(obj.get("reason") or "")[:200],
                        raw=text,
                    )
        except json.JSONDecodeError:
            pass

    # 2) 正则退化：只抓 verdict 字段
    m = re.search(r'"?verdict"?\s*[:=]\s*"?([A-Za-z_\u4e00-\u9fa5]+)"?', text)
    if m:
        v = _normalize_verdict(m.group(1))
        if v:
            reason = ""
            rm = re.search(r'"?reason"?\s*[:=]\s*"([^"]*)"', text)
            if rm:
                reason = rm.group(1)[:200]
            return ConclusionVerdict(
                verdict=v,
                rule=_normalize_rule(_search_rule(text)),
                reason=reason,
                raw=text,
            )

    # 3) 中文标签裸输出。
    # **必须按「否定优先、且匹配前先剥离反向词」处理**：中文里「不一致」包含
    # 「一致」、「不正确」包含「正确」。若直接按别名表顺序做子串匹配，
    # 「结论不一致」会被 `一致` 先命中，判成 consistent —— 把错误答案判成正确，
    # 这是本模块最危险的一类误判（实测已复现）。
    # 处置：①先判否定式（不一致/不正确/矛盾/错误），命中即 contradict；
    #       ②再对原文做反向词剥离，避免「部分不一致」这类表达被 `部分` 抢先。
    for neg in _NEG_CONTRADICT:
        if neg in text:
            return ConclusionVerdict(verdict=VERDICT_CONTRADICT,
                                     rule=_normalize_rule(_search_rule(text)),
                                     reason=text[:200], raw=text)
    for neg in _NEG_PARTIAL:
        if neg in text:
            return ConclusionVerdict(verdict=VERDICT_PARTIAL,
                                     rule=_normalize_rule(_search_rule(text)),
                                     reason=text[:200], raw=text)
    for alias, v in _VERDICT_ALIASES.items():
        if alias in text:
            return ConclusionVerdict(verdict=v, rule=_normalize_rule(_search_rule(text)),
                                     reason=text[:200], raw=text)
    return None


#: 否定式标签（**必须先于肯定式匹配**，见 `parse_verdict` 第 3 步注释）。
_NEG_CONTRADICT: tuple[str, ...] = ("不一致", "不正确", "不相容", "矛盾", "错误", "相反")
_NEG_PARTIAL: tuple[str, ...] = ("不完整", "部分一致", "部分正确")


def _normalize_verdict(value) -> str | None:
    if not isinstance(value, str):
        return None
    key = value.strip().strip('"').lower()
    if key in VERDICT_SCORE:
        return key
    return _VERDICT_ALIASES.get(key)


def _search_rule(text: str) -> str:
    m = re.search(r'"?rule"?\s*[:=]\s*"?([CPcp][1-4])"?', text)
    return m.group(1).upper() if m else "none"


def _normalize_rule(value) -> str:
    if not isinstance(value, str):
        return "none"
    v = value.strip().upper()
    return v if v in _VALID_RULES else "none"


# ---------------------------------------------------------------- κ 计算工具


def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    """普通 Cohen's κ（无序）。仅用于对照报告，**不要单独用它下结论**。"""
    return _kappa(a, b, weighted=False)


def quadratic_weighted_kappa(a: list[str], b: list[str]) -> float | None:
    """二次加权 κ（有序三档）。

    **这才是判断 judge 可用性的主指标**：三档有序，把「contradict→partial」与
    「contradict→consistent」当同等错误会低估一致性。
    """
    return _kappa(a, b, weighted=True)


def _kappa(a: list[str], b: list[str], *, weighted: bool) -> float | None:
    """κ = (Po - Pe) / (1 - Pe)。退化情形（Pe==1 或样本为空）返回 None。"""
    if not a or len(a) != len(b):
        return None
    labels = list(VERDICTS)
    n = len(a)
    idx = VERDICT_ORDER
    # 观察一致度
    po = 0.0
    # 混淆矩阵
    conf = {(x, y): 0 for x in labels for y in labels}
    for x, y in zip(a, b):
        if x not in idx or y not in idx:
            continue
        if weighted:
            d = abs(idx[x] - idx[y]) / (len(labels) - 1)
            po += 1.0 - d * d
        elif x == y:
            po += 1.0
        conf[(x, y)] += 1
    po /= n
    # 期望一致度（边缘分布乘积）
    row = {x: sum(conf[(x, y)] for y in labels) for x in labels}
    col = {y: sum(conf[(x, y)] for x in labels) for y in labels}
    pe = 0.0
    for x in labels:
        for y in labels:
            p = (row[x] / n) * (col[y] / n)
            if weighted:
                d = abs(idx[x] - idx[y]) / (len(labels) - 1)
                pe += p * (1.0 - d * d)
            elif x == y:
                pe += p
    if pe >= 1.0:
        return None
    return round((po - pe) / (1.0 - pe), 4)


def to_binary(verdicts: list[str]) -> list[str]:
    """三档 → 二元：`partial` 与 `contradict` 合并为 `wrong`。

    **口径名必须是 `conclusion_not_wrong` 而不是 `conclusion_correct`**：
    T15 类「基本正确但不完整」会被并入 `wrong`，若叫 `correct` 会把它误报成错。
    这是 κ 落在 0.4–0.6 时的预注册退化路径。
    """
    return ["consistent" if v == VERDICT_CONSISTENT else "wrong" for v in verdicts]


# ---------------------------------------------------------------- L1 调用入口


def judge_conclusion(
    question: str,
    gold_conclusion: str,
    answer: str,
    *,
    chat_fn=None,
    env: Mapping[str, str] | None = None,
    status: str | None = None,
) -> ConclusionVerdict | None:
    """对单题做结论一致性判定。

    返回 None 的情形（调用方必须区分，不可静默当 consistent）：
    1. 开关关闭（默认）；
    2. 缺金标准 `conclusion`（题集没有该字段，无法判定）；
    3. 没有注入 `chat_fn`（纯离线环境，不发起网络调用）；
    4. **该题没有实质答案**（give_up/degraded/空/拒答模板）——不是「结论错」，
       而是「没结论」，必须排除在分母外，否则会把限流算成法律错误。

    `chat_fn(prompt) -> str` 由调用方注入：**本模块不绑定任何具体模型**，
    以便用一个模型族做 judge、另一个模型族做交叉验证（JudgeBench 结论：
    单一 judge 不可信）。

    不在此处实现重试/限流：那是 `app/net.py` 与调用方的职责，重复实现会造出
    第二套重试语义（项目已因「两套口径」吃过一次亏）。
    """
    if not switch_on(env):
        return None
    if not (gold_conclusion or "").strip():
        return None
    if chat_fn is None:
        return None
    if not is_substantive_answer(answer, status):
        return None
    conclusion = extract_conclusion(answer)
    if not conclusion:
        return None
    basis = extract_basis(answer)
    prompt = build_prompt(question, gold_conclusion, conclusion, basis)
    raw = chat_fn(prompt)
    return parse_verdict(raw)


def summarize_verdicts(rows: list[dict]) -> dict:
    """把逐题判定汇总成 summary 字段（与 `app/judge.py::summarize` 并列使用）。

    `rows` 每项含 `conclusion_verdict`（可能为 None）与 `id`。
    分母只含**已判定**的题；判不出的题单独计数，绝不并入分母
    （否则「判不出」会被算成「答对了」）。
    """
    judged = [r for r in rows if r.get("conclusion_verdict")]
    n = len(judged)
    if not n:
        return {
            "conclusion_consistency_rate": None,
            "conclusion_n_judged": 0,
            "conclusion_n_unjudged": len(rows),
            "conclusion_verdict_counts": {},
            "conclusion_contradict_ids": [],
            "conclusion_partial_ids": [],
            "conclusion_note": "无已判定样本：judge 开关关闭或题集缺 conclusion 字段。",
        }
    counts = {v: 0 for v in VERDICTS}
    for r in judged:
        v = r["conclusion_verdict"]
        if v in counts:
            counts[v] += 1
    consistent = counts[VERDICT_CONSISTENT]
    not_wrong = consistent + counts[VERDICT_PARTIAL]
    return {
        # 主指标：严格口径，只有 consistent 才算“结论对”
        "conclusion_consistency_rate": round(consistent / n, 4),
        # 宽松口径：not_wrong 只排除 contradict，用于论文并列报告
        "conclusion_not_wrong_rate": round(not_wrong / n, 4),
        "conclusion_mean_score": round(
            sum(VERDICT_SCORE.get(r["conclusion_verdict"], 0.0) for r in judged) / n, 4
        ),
        "conclusion_n_judged": n,
        "conclusion_n_unjudged": len(rows) - n,
        "conclusion_verdict_counts": counts,
        "conclusion_contradict_ids": [r.get("id") for r in judged
                                       if r["conclusion_verdict"] == VERDICT_CONTRADICT],
        "conclusion_partial_ids": [r.get("id") for r in judged
                                   if r["conclusion_verdict"] == VERDICT_PARTIAL],
        "conclusion_note": (
            "conclusion_consistency_rate 是「结论与金标准一致」的比例（严格口径）；"
            "conclusion_not_wrong_rate 是「未出现结论矛盾」的比例（宽松口径）；"
            "两者用途不同，论文引用必须写明用的是哪一个。"
        ),
    }

# ---------------------------------------------------------------- M1 扩展：双位互换 / 异源交叉 / κ 退化 / content_ok

#: 双位互换开关（默认关）。关闭时 judge 链路为存量单序形态（逐位兼容）。
SWAP_ENV = "CIVIL_QA_JUDGE_SWAP"
#: 异源交叉臂开关（默认关）。关闭或不可达时报告标注「交叉验证未完成」。
CROSS_ENV = "CIVIL_QA_JUDGE_CROSS"


def swap_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWAP_ENV, "")).strip().lower() in _TRUTHY


def cross_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(CROSS_ENV, "")).strip().lower() in _TRUTHY


@dataclass(frozen=True)
class BiDirectionalVerdict:
    """双位互换判定：A 序（答案→金标准）+ B 序（金标准→答案）+ 综合保守档。

    `final` 取两序中**更低**档（VERDICT_ORDER 更小 = 更保守）：
    位置偏差抑制宁可漏报不可误报——与「解析失败按 contradict 记」同一立场。
    两序原始 verdict/rule/reason 均落盘，可事后审计分歧来源。
    """

    order_a: "ConclusionVerdict | None"
    order_b: "ConclusionVerdict | None"
    final: "ConclusionVerdict"

    def to_dict(self) -> dict:
        return {
            "order_a": self.order_a.to_dict() if self.order_a else None,
            "order_b": self.order_b.to_dict() if self.order_b else None,
            "final": self.final.to_dict(),
        }


def _conservative_merge(
    a: "ConclusionVerdict | None", b: "ConclusionVerdict | None"
) -> "ConclusionVerdict | None":
    """两序综合：取 VERDICT_ORDER 更小（更保守）的一档；同档取 A 序。"""
    if a is None and b is None:
        return None
    if a is None:
        return b
    if b is None:
        return a
    return a if VERDICT_ORDER.get(a.verdict, 0) <= VERDICT_ORDER.get(b.verdict, 0) else b


#: 解析失败按 contradict 记的哨兵判定（reason 标记 parse_failed，可审计）。
_PARSE_FAILED = None  # 惰性构造（frozen dataclass 实例在下方函数内创建）


def _parse_failed_verdict() -> "ConclusionVerdict":
    return ConclusionVerdict(
        verdict=VERDICT_CONTRADICT,
        rule="none",
        reason="judge 输出无法解析，按保守档记 contradict",
        raw="",
    )


def judge_bidirectional(
    question: str,
    gold_conclusion: str,
    answer: str,
    *,
    chat_fn=None,
    env: Mapping[str, str] | None = None,
    status: str | None = None,
) -> "BiDirectionalVerdict | None":
    """双位互换判定（spec 5.1 规则 5）：同题两序各判一次，综合取更低档。

    前置条件与 `judge_conclusion` 完全一致（主开关 + 金标准 + chat_fn +
    实质作答 + 结论句非空），另加 `CIVIL_QA_JUDGE_SWAP` 开启。
    任一序解析失败按该序 contradict 记（保守，绝不静默当 consistent）；
    **两序均失败返回 None**（归入 judge_unparsed，调用方必须区分）。
    单题两序合计成本红线 ≤15s / ≤1500 token（实测单序约 4s / 550 token）。
    """
    if not switch_on(env) or not swap_on(env):
        return None
    if not (gold_conclusion or "").strip():
        return None
    if chat_fn is None:
        return None
    if not is_substantive_answer(answer, status):
        return None
    conclusion = extract_conclusion(answer)
    if not conclusion:
        return None
    basis = extract_basis(answer)

    prompt_a = build_prompt(question, gold_conclusion, conclusion, basis)
    prompt_b = build_prompt(question, gold_conclusion, conclusion, basis, swapped=True)
    verdict_a = parse_verdict(chat_fn(prompt_a))
    verdict_b = parse_verdict(chat_fn(prompt_b))
    if verdict_a is None and verdict_b is None:
        return None
    a = verdict_a if verdict_a is not None else _parse_failed_verdict()
    b = verdict_b if verdict_b is not None else _parse_failed_verdict()
    return BiDirectionalVerdict(order_a=a, order_b=b, final=_conservative_merge(a, b))


@dataclass(frozen=True)
class CrossValidationReport:
    """跨模型（异源交叉）一致率报告。

    `agreement_rate`：主 judge 与异源 judge 逐题判定一致的比例。
    `disagreement_ids`：判定不一致的题（一致率 <0.8 时全部进入人工复核清单）。
    `self_enhancement_risk`：judge 与生成模型同源标记（MT-Bench：同源 judge
    存在自我增强偏差，报告必须显式标注，κ 校准为可信度支撑）。
    """

    agreement_rate: float | None
    n_compared: int
    disagreement_ids: list[str]
    self_enhancement_risk: bool
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "cross_agreement_rate": self.agreement_rate,
            "cross_n_compared": self.n_compared,
            "cross_disagreement_ids": list(self.disagreement_ids),
            "cross_self_enhancement_risk": self.self_enhancement_risk,
            "cross_note": self.note,
        }


def cross_validate(
    judged_rows: Sequence,
    cross_rows: Sequence,
    *,
    judge_model: str = "",
    generator_model: str = "",
) -> CrossValidationReport:
    """按 id 对齐主 judge（A 臂）与异源 judge（B 臂）判定，算跨模型一致率。

    一致率 <0.8 时分歧题全部进入 `disagreement_ids`（人工复核清单）；
    题号交集为空返回 n_compared=0 并 note 说明（不抛异常——异源臂不可达
    是既有先例，降级路径必须无异常）。只读：不修改任何 row。
    `self_enhancement_risk` 由模型族推断（两模型名共享族名 token 即同源），
    调用方也可显式传入模型名做精确判断。
    """
    a_by_id = {str(r.get("id") or ""): r.get("verdict") for r in judged_rows}
    b_by_id = {str(r.get("id") or ""): r.get("verdict") for r in cross_rows}
    common = [tid for tid in a_by_id if tid in b_by_id]
    common = [tid for tid in common if a_by_id[tid] and b_by_id[tid]]

    if not common:
        return CrossValidationReport(
            agreement_rate=None,
            n_compared=0,
            disagreement_ids=[],
            self_enhancement_risk=False,
            note="题号交集为空（或双臂均无判定）：交叉验证未完成，一致率不产出。",
        )

    disagree = [tid for tid in common if a_by_id[tid] != b_by_id[tid]]
    rate = round(1.0 - len(disagree) / len(common), 4)

    risk = False
    jm, gm = (judge_model or "").lower(), (generator_model or "").lower()
    if jm and gm:
        # 族名 token 共享即视为同源（nemotron 系列互为同源；不同厂为异源）
        ja = {tok for tok in jm.replace("/", " ").replace("-", " ").split() if len(tok) >= 4}
        ga = {tok for tok in gm.replace("/", " ").replace("-", " ").split() if len(tok) >= 4}
        risk = bool(ja & ga)

    notes = []
    if rate < 0.8:
        notes.append(f"一致率 {rate} < 0.8：分歧题 {disagree} 全部进入人工复核清单。")
    if risk:
        notes.append(
            f"judge（{judge_model}）与生成模型（{generator_model}）同源，"
            "存在 self-enhancement 风险，论文必须显式标注并以 κ 校准为可信度支撑。"
        )
    return CrossValidationReport(
        agreement_rate=rate,
        n_compared=len(common),
        disagreement_ids=disagree,
        self_enhancement_risk=risk,
        note=" ".join(notes),
    )


#: κ 退化路径（spec 5.1 规则 8，纯函数、确定性、同输入恒同输出）：
#:   κ ≥ 0.6 且 CI 下界 ≥ 0.6        → three_tier（三档主口径）
#:   κ ∈ [0.4, 0.6)                   → binary（conclusion_not_wrong 二元口径）
#:   其余（κ<0.4 或 CI 跨阈下界）     → manual（judge 降级为缺陷发现工具）
CaliberMode = Literal["three_tier", "binary", "manual"]


def kappa_degradation_path(
    kappa_weighted: float | None,
    ci_low: float | None,
) -> CaliberMode:
    """κ 退化路径判据（预注册路径，禁止事后换口径）。

    κ 为 None（退化样本无法计算）→ manual。CI 下界为 None（bootstrap 失败）
    视为跨阈风险 → 保守取 manual。
    边界口径：κ 恰为 0.6 且 CI 下界恰为 0.6 → three_tier（闭区间下界）；
    κ 恰为 0.4 → binary（[0.4, 0.6) 左闭右开）。
    """
    if kappa_weighted is None:
        return "manual"
    if kappa_weighted < 0.4:
        return "manual"
    if kappa_weighted < 0.6:
        return "binary"
    # κ ≥ 0.6：CI 下界必须同样达标，否则 CI 跨阈 → judge 不足以支撑三档口径
    if ci_low is not None and ci_low >= 0.6:
        return "three_tier"
    return "manual"


@dataclass(frozen=True)
class ContentOkStats:
    """content_ok_rate（第四层联合指标）：passed ∧ consistent。

    分母 = 全部题数（与 completion / gold_cover 同分母），保证
    content_ok ≤ completion 恒成立——若分母取实质作答题（< n），比率会被
    抬高、与 completion 失去可比性，这是「分母变小指标变好看」的失效模式。
    """

    rate: float | None
    n_denominator: int
    n_ok: int
    fail_ids: list[str]

    def to_dict(self) -> dict:
        return {
            "content_ok_rate": self.rate,
            "content_ok_n": self.n_denominator,
            "content_ok_n_ok": self.n_ok,
            "content_ok_fail_ids": list(self.fail_ids),
        }


def compute_content_ok_rate(rows: Sequence) -> ContentOkStats:
    """内容层合格率：既有验收闸门（passed）与结论一致性（consistent）联合判定。

    与流程层 completion 区分：completion 只说「走出闸门」，content_ok 说
    「走出闸门且结论与金标准一致」。`fail_ids` 精确到「passed 但非 consistent」
    的题号（逐题可追溯，修复优先级排序依据）。
    verdict 字段兼容两种形态：`conclusion_verdict`（judge row）与
    `conclusion.verdict`（merge 后 row）。
    无已判定题 → rate=None（不进主表，与 conclusion_n_judged=0 同形态）。
    """
    n = len(rows)
    if n == 0:
        return ContentOkStats(rate=None, n_denominator=0, n_ok=0, fail_ids=[])

    def _verdict_of(r: dict) -> str | None:
        v = r.get("conclusion_verdict")
        if v is None:
            c = r.get("conclusion")
            if isinstance(c, dict):
                v = c.get("verdict")
        return v if isinstance(v, str) else None

    judged = [r for r in rows if _verdict_of(r)]
    if not judged:
        return ContentOkStats(rate=None, n_denominator=n, n_ok=0, fail_ids=[])

    ok_rows = [r for r in judged
               if str(r.get("status") or "") == "passed"
               and _verdict_of(r) == VERDICT_CONSISTENT]
    fail_ids = [str(r.get("id") or "") for r in judged
                if str(r.get("status") or "") == "passed"
                and _verdict_of(r) != VERDICT_CONSISTENT]
    return ContentOkStats(
        rate=round(len(ok_rows) / n, 4),
        n_denominator=n,
        n_ok=len(ok_rows),
        fail_ids=fail_ids,
    )
