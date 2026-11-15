"""法律条文适用性校验（P0-2）与三层引用核验（P0-3）的公共入口。

设计边界（为什么这样做）：

1. **确定性优先**：年龄→民事行为能力、主体身份、场景、构成要件一律由代码判定；
   本包不调用任何模型。LLM 在本设计里只被允许做「从题面抽事实」，而当前实现
   连这一步也是纯正则，见 ``facts.extract_facts``。
2. **条件取自条文原文**：一条文的适用条件不是写死的法律知识，而是按词表在
   ``data/index/`` 的真实正文里**字面命中**的。正文没提的主体，不会被判成
   「要求该主体」，见 ``conditions.conditions_of_text``。
3. **事实不明 → unknown**：题面没给年龄就是 unknown，不补默认值；无法判定时
   给「信息不足」，绝不判「不适用」，见 ``schema.ApplicabilityLevel``。
4. **默认关**：``CIVIL_QA_APPLICABILITY`` 未设真值时 ``rerank.switch_on()`` 为假，
   调用方原样返回输入（``rerank.apply_rerank`` 首支、``app/verify/chain.py``
   的开关分支），关掉时行为逐位等于改动前。
5. **不批量生成法律结论性元数据**：语料无结构化适用条件字段，故仅提供
   ``schema.AnnotationRecord`` 兼容结构，候选标注只落盘到
   ``reports/待人工核验清单-适用性-*.md``；``schema.load_annotations`` 只接受
   ``verification_status == "verified"`` 且写了依据与核验人的记录，未核验的
   一律不参与判定。
"""
from __future__ import annotations

from .facts import Facts, extract_facts
from .matcher import evaluate
from .rerank import apply_rerank, rank_signal, switch_on
from .schema import (
    RESULT_FIELDS,
    AnnotationRecord,
    ApplicabilityLevel,
    ApplicabilityResult,
    load_annotations,
)

__all__ = [
    "RESULT_FIELDS",
    "AnnotationRecord",
    "ApplicabilityLevel",
    "ApplicabilityResult",
    "Facts",
    "apply_rerank",
    "evaluate",
    "extract_facts",
    "load_annotations",
    "rank_signal",
    "switch_on",
]
