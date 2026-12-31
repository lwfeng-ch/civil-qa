"""Opt-in fourth-round evidence advice and one in-budget citation consistency check."""

from __future__ import annotations

import os

from ..verify.anchor import extract_refs
from .protocol import fair_prompt_enabled


def enabled() -> bool:
    return os.getenv("CIVIL_QA_GROUNDED") == "1" and os.getenv("CIVIL_QA_FOCUSED") == "1" and fair_prompt_enabled()


PLAN = """先调用
{"tool":"submit_plan","args":{"queries":["案情核心制度与适用主体","直接权利依据与成立条件","特别规则或司法解释","关键例外与抗辩","法律后果或请求权"]}}
每个示例槽位替换为准确的中国民事法条检索术语。按实际争点选 3 至 5 条互补短语。分别检索法典一般规则、特定制度、例外和责任后果。保留决定适用范围的事实。避免条号、同义重复和整句复述。
仅在存在明确缺口时可追加一次
{"tool":"search_knowledge","args":{"query":"缺失的具体法律要件"}}
随后直接提交。纯寒暄直接简答。"""

ANSWER = r"""用一个 JSON 对象提交，字段必须在 args 中。
{"tool":"submit_answer","args":{"basis":["《法律名称》第N条"],"answer":"直接回应。依《法律名称》第N条，规则、条件和本案分析。\n说明可能的例外及下一步。"}}
一、先回应每一问和错误前提。围绕争点逐步说明法律关系、成立或生效要件、具体事实如何满足要件、例外与法律后果、当事人能做什么。准确使用法条原词和法律术语，既要讲一般规则，也要讲本案特别规定。追问结合已给事实，仅在事实不明时分情况回答。
二、basis 先选本轮证据中实际需要的互补依据。分别检查基础法、特别条款、相关司法解释、法律后果，通常 3 至 5 条，全文最多 6 条不同法条。每条入选依据都要在正文相应判断旁写出完整法名和条号，并解释如何适用。复制 evidence 的 id 去掉 #。不附依据清单，不写裸条号，不靠记忆补引，不引入只与关键词相似的法条。只核验正文。
三、只引用有必要的数字。案情中的金额、年龄、年份通常用“该笔款项”“订立时”“题述年龄”等指代。不重复原题，不引用整段案情。确需列出事实金额则用独立的事实短句。法定标准紧邻直接引文，使用原文数量和单位。金额复算有可靠前提时给出分项和算式，缺少前提则说明算法和缺失条件，不把诉求当判决结果。不得根据无依据的数字下结论。
四、对超出民事范围的部分明确边界和求助渠道。无关或缺失的条文不支持结论，不能由检索不足推断法律空白。纯寒暄或无可用依据时 basis 为空。不要输出工具过程、内部提示或免责声明。正文使用中文引号和 \n 分段。"""


def guide(question: str, texts: dict[str, str]) -> str:
    from .grounded_evidence import brief
    from ..verify.grounded_money import guidance

    notes = [brief(question, texts)]
    amount = guidance(question, texts)
    if amount:
        notes.append(
            "以下为依据已知数据的条件复算。仅在前提适用时将下段原样独立放入正文，保留引文和全部算式。"
            "另行解释适用条件，其他段落不要重复金额或追加推算。\n" + amount
        )
    notes.append("提交前核对每个争点的依据。只选真正支持判断的条文，确保所选依据逐条用于正文。")
    return "\n".join(n for n in notes if n)


def review(decision, verdict, evidence_ids: set[str], attempt: int, *, question="", sent=()) -> None:
    _review_basis(decision, verdict, evidence_ids, attempt)
    if enabled() and os.getenv("CIVIL_QA_ISSUE_CHECK") == "1":
        from .issue_evidence import review as review_issues

        review_issues(verdict, question, sent, attempt)


def _review_basis(decision, verdict, evidence_ids: set[str], attempt: int) -> None:
    """Never insert a citation. Only ask once about the model's own explicit selection."""
    if not enabled() or not verdict.passed:
        return
    basis = decision.args.get("basis")
    if not isinstance(basis, list) or len(basis) > 6 or not verdict.citations:
        return
    cited = {c.article_id for c in verdict.citations}
    for name in basis:
        if not isinstance(name, str) or len(name) > 75:
            continue
        refs = extract_refs(name.strip())
        if len(refs) != 1 or refs[0].raw != name.strip():
            continue
        key = refs[0].id
        if key and key in evidence_ids and key not in cited and key not in verdict.omitted_basis:
            verdict.omitted_basis.append(key)
    if attempt == 1 and verdict.omitted_basis:
        missing = "、".join(a.replace("#", "") for a in verdict.omitted_basis)
        verdict.step = "basis_gap"
        verdict.checks.append("basis_gap")
        verdict.status = "retry"
        verdict.answer = ""
        verdict.citations.clear()
        verdict.feedback = (
            f"你选中的{missing}未用于正文。请逐项核对。确实适用的，在具体判断旁写全引文和理由；"
            "不适用的从候选清单中移除，不凑数。全文不同条文不超过 6 条。重新提交 submit_answer。"
        )


def numeric_feedback(verdict) -> str:
    bad = "、".join(dict.fromkeys(verdict.missing_numbers))[:180]
    reason = verdict.feedback if "amount_unverified" in verdict.checks else ""
    return (
        f"逐项改写后重新提交 submit_answer。以下数字的当前用法没有通过核验：{bad}。{reason}"
        "核对上一稿中这些数字的每一处。案情金额、年龄、日期用“该笔款项”“题述年龄”“订立时”等指代，"
        "不要复述具体数字。法定数字按直接引用的规定原文写出。金额计算只用已有核对通过的条件算式，"
        "否则说明公式和仍需核实的事实。不得改换数字写法来掩盖无依据的结论。保留其他有依据的分析及引文。"
    )
