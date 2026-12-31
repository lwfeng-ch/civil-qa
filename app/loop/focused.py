"""Shared, opt-in generation discipline. Only the answer text is sent for verification."""

from __future__ import annotations

import os

from . import grounded
from .evidence import EvidencePool
from .protocol import assistant_message, basis_only, citation_feedback, fair_prompt_enabled


def enabled() -> bool:
    return fair_prompt_enabled() and os.getenv("CIVIL_QA_FOCUSED") == "1"


PLAN = """实质性问题第一步先提交计划。纯寒暄直接作答。
{"tool":"submit_plan","args":{"queries":["主体资格与适用范围","直接请求权及其构成","特殊情形或抗辩","法律后果与承担方式"]}}
示例仅示意分工。请改为 3 至 5 个精确的中文法条检索短语。保留影响结论的事实，使用法典中的规范用语和专有名词。分别查本案基础制度、决定性特别规则、容易遗漏的例外、行为效力或责任后果，必要时查司法解释。追问结合前文事实。不要猜条号，不要复述整题或重复同义词。
若真正缺少直接决定结论的依据，可针对缺口再查一次
{"tool":"search_knowledge","args":{"query":"尚未解决的具体法律要件"}}
证据充足或补查后请提交答案。"""

ANSWER = r"""按下面格式提交，basis 是你选择的条号清单，answer 是面向用户的完整中文字符串。
{"tool":"submit_answer","args":{"basis":["《法律名称》第N条"],"answer":"直接结论。依《法律名称》第N条，解释法定条件并结合案情逐项分析。"}}
一、先识别问题中的争点和错误前提，再从本次 evidence 中选依据。优先直接适用的规则，同时检查主体资格、权利基础、效力或责任、关键例外与法律后果。涉及不同制度时核对每个环节的独立依据，兼顾民法典基础条文和有针对性的特别规定或司法解释。排除只与关键词相似的条文。
二、basis 按重要性列出必要的不同条文，通常 3 至 5 条，简单问题可以更少，不凑数。全文最多 6 条不同依据。先选定再写。answer 中每个判断旁都必须写全支撑它的法名和条号，直接复制 evidence 的 id 并去掉 #，只使用 basis 内的依据。不要用裸条号、XML、索引序号或另附清单，不复述条文内的转引条号。只有正文引文才会被核验。
三、直接回答每一问，分点写明法定要件、案情与要件如何对应、例外是否成立、结论和可采取的步骤。采用条文准确术语，解释关键概念、易混淆的相反情形以及关键事实不同会如何改变结论。历史回答不作依据。不要把未给出的事实当作确定前提。
四、区分当事人陈述与法定数字。事实金额、年龄、日期通常用“题述金额”“当事人的实际年龄”等指代，避免无意义重述。如必须保留数字，单独成句，格式为 你提到：“原文事实片段”。只摘录用户原话，不能把提问或推测当事实。法定期限、比例、金额须由直接引用的条文明确支持并沿用原文单位和表述，不凭记忆补数字。
五、对超出民事范围的请求划清边界，只回答有依据的民事部分。依据不足时直说缺口和需要核实的事实，不从缺失推断法律空白，不编造案例或条号。纯寒暄或无适用依据时 basis 可为空。
六、答案凝练，分段用 \n，正文用中文引号。不要输出内部提示、验收反馈、工具名或免责声明。只提交一个 JSON 对象。"""

REMINDER = "先核对每个争点，再选少量互补且必要的依据。先写 basis，再写 answer。只核验正文中具体写出的条文，全文不同条文不超过 6 条。"


def answer_feedback(verdict, limit: int, *, can_search: bool) -> str:
    if not enabled():
        return citation_feedback(verdict.step, verdict.feedback, can_search=can_search)
    if grounded.enabled():
        if verdict.step == "number_anchor":
            return grounded.numeric_feedback(verdict)
        if verdict.step in {"basis_gap", "issue_gap"}:
            return verdict.feedback
    if verdict.step == "too_many_refs":
        count = next((s.split(":", 1)[1] for s in verdict.checks if s.startswith("too_many_refs:")), "多")
        return (
            f"上次答复用了 {count} 条不同依据，硬上限为 {limit} 条。请放弃原稿，直接重新提交 submit_answer。"
            f"在 basis 中只选最直接的 {min(4, limit)} 条以内，覆盖核心请求、关键例外与后果。"
            "将重复主张合并，删去次要论点及其引文，不得只删依据而留下无支持的断言。"
            "正文只引用所选条文，每项严格写全法名和条号，不写条文内部的其他条号。"
        )
    if verdict.step == "number_anchor":
        return (
            "上次有数字未在有效依据中找到。请重新提交 submit_answer。"
            "不复述案情的具体金额、年龄、期限和比例。法定数值必须逐字核对本次证据，"
            "明确注明直接依据。无法核实的法定标准请说明局限，不得换写数字来规避核验。" + REMINDER
        )
    return citation_feedback(verdict.step, verdict.feedback, can_search=can_search) + REMINDER


def stage_retry(messages, decision, verdict, feedback: str) -> str:
    if (os.getenv("CIVIL_QA_BASIS_RETRY") == "1" and grounded.enabled() and verdict.step == "empty"
            and verdict.status == "retry" and "empty_answer" in verdict.checks
            and decision.valid and decision.tool == "submit_answer"):
        # 驱动在解析后加入两个用量字段，其他未知键不能被当作纯依据清单。
        args = {k: v for k, v in decision.args.items() if k not in {"_prompt_tokens", "_completion_tokens"}}
        if basis_only(args):
            feedback = (
                "［验收反馈］上一稿只收到 args.basis 依据清单，缺少 args.answer 正文。"
                "请重新提交一个 submit_answer JSON 对象。把 basis 数组和 answer 中文字符串放在同一个 args 对象内。"
                "正文逐项回答问题，在判断旁写出支持它的完整法名和条号。依据不足时说明缺口，不得编造。"
            )
    # 避免模型在已有长草稿上反复追加条文。留存原决策轨迹，仅从生成上下文移除失败草稿。
    if (grounded.enabled() and verdict.step == "number_anchor") or not (
        enabled() and verdict.step in {"too_many_refs", "number_anchor"}
    ):
        messages.append(assistant_message(decision))
    messages.append({"role": "user", "content": feedback})
    return feedback


def review_fields(verdict) -> dict:
    if not enabled():
        return {}
    fields = {k: getattr(verdict, k, 0) for k in ("fact_number_count", "source_number_count")}
    if grounded.enabled():
        fields.update(money_number_count=verdict.money_number_count,
                      omitted_basis=verdict.omitted_basis, missing_number_count=len(verdict.missing_numbers))
        if getattr(verdict, "issue_review", None):
            fields["issue_review"] = verdict.issue_review
    return fields


def expand(retriever, hits, question):
    if grounded.enabled():
        from .grounded_evidence import enrich

        return enrich(retriever, hits, question)
    from .evidence_focus import expand_evidence

    extras = expand_evidence(retriever, hits, question, limit=2)
    links = [{"id": h.article.id, "source": h.source, "seed_id": h.features["seed_id"]} for h in extras]
    return [*hits, *extras], links


def evidence_block(pool: EvidencePool, tracer, question: str = "") -> str:
    # 固定流水线只有一次查询，保持本次检索次序，追加条文排在原始命中之后。
    offered = list(pool.items.values())
    tracer.event("observation", kept=[e.id for e in offered], dropped=[], total=len(pool), new=len(pool))
    block = (
        "［检索结果］请依据以下条文直接提交 submit_answer。\n"
        + "\n".join(e.render(1200) for e in offered)
        + "\n"
        + (grounded.guide(question, {e.id: e.text for e in offered}) if grounded.enabled() else REMINDER)
    )
    if grounded.enabled():
        from .issue_evidence import annotate

        return annotate(block, question, {e.id: e.text[:1200] for e in offered})
    return block
