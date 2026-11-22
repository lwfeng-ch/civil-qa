"""确定性验收判定树（五步）。

提交答案不是终点：每一次 submit_answer 都要经过同一棵判定树，
通过才允许对外输出；不通过则以「验收反馈」消息回注对话，模型下一轮修正重交。
重试耗尽仍不合格 -> 放弃作答，输出降级话术（宁不答，不编造）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..config import VerifyConfig
from ..retrieval.hybrid import Retriever
from .anchor import run_anchor
from .chain import run_chain
from .chain import switch_on as chain_switch_on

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

    @property
    def passed(self) -> bool:
        return self.status == "pass"


def is_smalltalk(text: str) -> bool:
    t = (text or "").strip()
    return any(re.search(p, t) for p in SMALLTALK_PATTERNS)


def is_no_answer_claim(text: str) -> bool:
    return any(re.search(p, text) for p in NO_ANSWER_PATTERNS)


def out_of_scope(question: str) -> str | None:
    for pattern, label in SCOPE_BLOCK_PATTERNS:
        if re.search(pattern, question):
            return label
    return None


def _strip_refs(answer: str, raws: list[str]) -> str:
    out = answer
    for raw in raws:
        out = out.replace(raw, "")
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
        )
        # `refs:N` 是**信息项**，不是门控：N = len(report.checks)，即本轮抽到的全部
        # RefCheck（`anchor.run_anchor` 对每条 Ref 都 append 一个，含悬空与编造）；
        # 门控数的是 report.ok，二者不是同一个量。实测 eval-2688-transport 的 T85
        # 出现 `refs:7` 且**无** `too_many_refs`（`dangling_stripped:1`、citations=4）；
        # `tests/test_refs_semantics.py` 有合成断言「6 条 ok + 1 条悬空 → refs:7 且 pass」。
        # 真正的超限打回写的是下方门控的 `too_many_refs:N`，两者不可混用。
        res.checks.append(f"refs:{len(report.checks)}")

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

        if report.missing_numbers:
            res.step = "number_anchor"
            nums = "、".join(report.missing_numbers)
            res.feedback = (
                f"［验收反馈］以下数值在被引条文中找不到出处：{nums}。"
                "请核对金额、期限、比例是否与条文原文一致，或删除无出处的数值。"
            )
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
        if self.cfg.max_refs:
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

        res.status = "pass"
        if res.step != "chain_partial":
            res.step = "pass"
        res.answer = (res.answer or answer).strip()
        res.citations = citations
        return res
