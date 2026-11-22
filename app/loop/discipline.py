# -*- coding: utf-8 -*-
"""生成纪律（P0-4 / P0-5）：作答前拆解、作答后覆盖校验、结论与结构校验。

默认关闭。`CIVIL_QA_GEN_DISCIPLINE` 未设真值时本模块不产生任何行为，引擎路径与改动前
逐位相同；反事实守卫见 `tests/test_loop_discipline.py`（把本模块函数换成会抛异常的桩：
关闭时引擎仍跑通，打开时才会真的被调用）。

判据只看「问题文本—答案文本」的可测形态，**不按题号、不按标准答案实现**：

1. 拆解：answer_type / required_points / facts / unknown_facts
2. 覆盖：Question Coverage（covered / partially_covered / uncovered），
   缺核心要点时**优先定向补答**，不默认拒答
3. 结论与结构：已有证据支撑时不得用「取决于…」作结论；被问的定性问题必须正面回答

覆盖度量统一走 `app.judge.text_overlap`（与 `app/loop/citation.py` 同源），
不另立第二套近似匹配——本项目已经因为「两套覆盖口径」吃过一次亏
（见 `app/judge.py` 模块 docstring）。
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

from ..judge import text_overlap

#: 显式开关。默认关闭：关闭时本模块不产生任何行为，也不影响验收判定。
SWITCH_ENV = "CIVIL_QA_GEN_DISCIPLINE"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: 与 `app/judge.py::KEY_POINT_THRESHOLD` 同值同源：要点常是概括措辞、答案会换说法，
#: 阈值过高会把已覆盖的要点判成缺失。改这里必须同时改那里，否则又变成两套覆盖口径。
COVERAGE_THRESHOLD = 0.40

ANSWER_TYPE_DEFINITIVE = "definitive"
ANSWER_TYPE_COMPARISON = "comparison"
ANSWER_TYPE_PROCEDURE = "procedure"
ANSWER_TYPE_GENERAL = "general"
ANSWER_TYPES = (
    ANSWER_TYPE_DEFINITIVE,
    ANSWER_TYPE_COMPARISON,
    ANSWER_TYPE_PROCEDURE,
    ANSWER_TYPE_GENERAL,
)

_COMPARISON_RE = re.compile(r"区别|不同|差异|哪个更")
_DEFINITIVE_RE = re.compile(r"算不算|是不是|属不属于|是否|能不能|可不可以|有没有|构成|算作")
_PROCEDURE_RE = re.compile(r"怎么办|如何|怎么处理|怎么要回|流程|途径|救济")
_MARKER_RE = re.compile(
    r"算不算|是不是|属不属于|是否属于|是否构成|是否|能不能|可不可以|有没有|算作"
)

_SPLIT_RE = re.compile(r"[，,；;。？?！!、\n]+")
_NUMFRAME_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:周岁|岁|元|万元|年|个月|月|日|天|%|％|倍)")
_UNKNOWN_RE = re.compile(r"未|没有|不知|是否约定|有没有约定|多少|多久|几岁|几个人")
#: 案情载体词：题面出现这些词说明有纸面事实要素，答案应落到该要素上。
#: 这不是法条清单，也不参与覆盖判定的阈值，只用于拆解的 facts 一栏。
_FACT_CARRIERS = ("合同", "协议", "约定", "条款", "告示", "通知", "短信", "收据", "发票", "转账记录")

_TRIM_CHARS = "的了么呢吗吧啊，,？?。 　"


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    """开关是否打开。默认关闭，只认显式真值字符串。"""
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


@dataclass(frozen=True)
class QuestionFrame:
    """作答前的题目拆解结果（写进轨迹，便于逐题复盘）。"""

    answer_type: str = ANSWER_TYPE_GENERAL
    required_points: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()
    unknown_facts: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "answer_type": self.answer_type,
            "required_points": list(self.required_points),
            "facts": list(self.facts),
            "unknown_facts": list(self.unknown_facts),
        }


def detect_answer_type(question: str) -> str:
    """题目类型：先判比较、再判定性、最后判程序（顺序即优先级）。"""
    q = question or ""
    if _COMPARISON_RE.search(q):
        return ANSWER_TYPE_COMPARISON
    if _DEFINITIVE_RE.search(q):
        return ANSWER_TYPE_DEFINITIVE
    if _PROCEDURE_RE.search(q):
        return ANSWER_TYPE_PROCEDURE
    return ANSWER_TYPE_GENERAL


def _segments(question: str) -> list[str]:
    out: list[str] = []
    for raw in _SPLIT_RE.split(question or ""):
        s = raw.strip().strip(_TRIM_CHARS)
        if len(s) < 3:
            continue
        if s not in out:
            out.append(s)
    return out


def decompose(question: str, max_points: int = 5) -> QuestionFrame:
    """作答前拆解：answer_type / required_points / facts / unknown_facts。"""
    q = question or ""
    segs = _segments(q)
    facts: list[str] = [m.group(0) for m in _NUMFRAME_RE.finditer(q)]
    facts += [w for w in _FACT_CARRIERS if w in q]
    unknown = [s for s in segs if _UNKNOWN_RE.search(s)]
    return QuestionFrame(
        answer_type=detect_answer_type(q),
        required_points=tuple(segs[:max_points]),
        facts=tuple(dict.fromkeys(facts)),
        unknown_facts=tuple(unknown[:3]),
    )


def decisive_objects(frame: QuestionFrame, min_len: int = 2) -> tuple[str, ...]:
    """被问定性问题的「对象」候选（「算不算格式条款」→「格式条款」）。

    只从题面自身的措辞切分，不引入任何外部词表；切不出实义对象时返回空，
    此时不做定性覆盖判定——宁可漏判，也不误判成「答非所问」。
    """
    if frame.answer_type != ANSWER_TYPE_DEFINITIVE:
        return ()
    out: list[str] = []
    for point in frame.required_points:
        if not _DEFINITIVE_RE.search(point):
            continue
        for part in _MARKER_RE.split(point):
            s = part.strip().strip(_TRIM_CHARS)
            if len(s) >= min_len and s not in out:
                out.append(s)
    return tuple(out[:3])


STATUS_COVERED = "covered"
STATUS_PARTIAL = "partially_covered"
STATUS_UNCOVERED = "uncovered"


@dataclass(frozen=True)
class PointCoverage:
    point: str
    score: float
    covered: bool
    kind: str = "required"


@dataclass(frozen=True)
class CoverageReport:
    status: str = STATUS_COVERED
    points: tuple[PointCoverage, ...] = ()
    missing: tuple[str, ...] = ()

    @property
    def covered_ratio(self) -> float:
        if not self.points:
            return 1.0
        return sum(1 for p in self.points if p.covered) / len(self.points)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "covered_ratio": round(self.covered_ratio, 3),
            "points": [
                {
                    "point": p.point,
                    "score": round(p.score, 3),
                    "covered": p.covered,
                    "kind": p.kind,
                }
                for p in self.points
            ],
            "missing": list(self.missing),
        }


def question_coverage(
    frame: QuestionFrame,
    answer: str,
    threshold: float = COVERAGE_THRESHOLD,
) -> CoverageReport:
    """Question Coverage：题面要点（含定性对象）在答案里的覆盖情况。"""
    text = answer or ""
    points: list[PointCoverage] = []
    for p in frame.required_points:
        score = text_overlap(p, text)
        points.append(PointCoverage(p, score, score >= threshold))

    objs = decisive_objects(frame)
    if objs:
        scores = [(o, text_overlap(o, text)) for o in objs]
        best = max(scores, key=lambda x: x[1])
        covered = any(s >= threshold for _, s in scores)
        label = " + ".join(o for o, _ in scores)
        points.append(PointCoverage(label, best[1], covered, "decisive"))

    missing = tuple(p.point for p in points if not p.covered)
    if not points or not missing:
        status = STATUS_COVERED
    elif len(missing) == len(points):
        status = STATUS_UNCOVERED
    else:
        status = STATUS_PARTIAL
    return CoverageReport(status, tuple(points), missing)


# ---------------------------------------------------------------- 缺陷分类

DEFECT_MISSING_EVIDENCE = "missing_evidence"
DEFECT_WRONG_APPLICABILITY = "wrong_applicability"
DEFECT_MISSING_POINTS = "missing_question_points"
DEFECT_VAGUE_CONCLUSION = "vague_conclusion"
DEFECT_CITATION_MISMATCH = "citation_mismatch"
DEFECT_TOO_MANY_REFS = "too_many_refs"
DEFECT_OUT_OF_SCOPE = "out_of_scope"

DEFECTS = (
    DEFECT_MISSING_EVIDENCE,
    DEFECT_WRONG_APPLICABILITY,
    DEFECT_MISSING_POINTS,
    DEFECT_VAGUE_CONCLUSION,
    DEFECT_CITATION_MISMATCH,
    DEFECT_TOO_MANY_REFS,
    DEFECT_OUT_OF_SCOPE,
)

#: 「把判断推回给用户」的措辞。只在结论窗口内命中且已有证据支撑时才算缺陷：
#: 无证据时的含糊是诚实的，不该被打回（v4 第六节第 1 条本来就这样要求）。
VAGUE_MARKERS = (
    "取决于",
    "视情况而定",
    "视具体情况而定",
    "要看你",
    "需结合具体",
    "不能一概而论",
    "无法一概而论",
    "看具体情况",
    "尚不能确定",
    "难以判断",
)

#: 结论窗口：只看答案开头这么多字。缺陷是「结论段不作为」，不是「全文出现某个词」。
CONCLUSION_WINDOW = 400

#: 结构提示用的线索词（软信号，不阻断、不改判定，只进轨迹与修复反馈）。
_SECTION_CUES = {
    "legal_basis": ("《", "条"),
    "exception": ("例外", "除非", "但书", "不影响", "除此之外", "另需注意"),
    "consequence": ("责任", "赔偿", "返还", "承担", "后果", "无效", "撤销"),
}


def conclusion_is_vague(
    answer: str,
    has_evidence: bool,
    window: int = CONCLUSION_WINDOW,
) -> bool:
    """有证据支持时不得用「取决于…」作结论；无证据时不判（那时含糊是诚实的）。"""
    if not answer or not has_evidence:
        return False
    head = answer[:window]
    return any(m in head for m in VAGUE_MARKERS)


def missing_sections(answer: str) -> tuple[str, ...]:
    """结构提示（软信号，不阻断）：法律依据 / 例外与限制 / 责任后果 三处的缺项。"""
    text = answer or ""
    out: list[str] = []
    for key, cues in _SECTION_CUES.items():
        if not any(c in text for c in cues):
            out.append(key)
    return tuple(out)


#: 系统模板答复（拒答 / 降级 / 校验失败 / 范围守卫）不是「待修复的答案」。
#:
#: 为什么必须在这里拦掉（2026-11-15 实测 A5 臂，同 12 题、四开关开 + JSON_MODE）：
#: `structure:missing_question_points` 命中 8/12，其中 5 题随后提交与上一轮**逐字相同**
#: 的答案，被 `engine.py` 的 `repeated_answer` / `retry_exhausted` 收口，passed 由 11 掉到 4。
#: 对模板答复判「缺要点」只会把预算烧在不可能改好的重写上。
_NON_ANSWER_MARKERS = (
    "暂不作答",
    "未能完成",
    "未能通过引用核验",
    "本系统面向民事法律咨询",
)


def is_system_template(answer: str) -> bool:
    """是否是系统模板答复（拒答 / 降级 / 校验失败），而不是模型写的实质答案。"""
    text = answer or ""
    return any(m in text for m in _NON_ANSWER_MARKERS)


def detect_structure_defects(
    frame: QuestionFrame,
    answer: str,
    has_evidence: bool,
    coverage: CoverageReport | None = None,
) -> tuple[str, ...]:
    """结构与结论缺陷。只描述可测形态，不裁决对错，也不决定是否拒答。

    2026-11-15 修正（依据 A5 臂实测，不是推测）：

    1. `required_points` 由 `decompose()` 按标点切出的**整段子句**得来，与答案的字面
       重合必然低于 `COVERAGE_THRESHOLD`，于是 `cov.status == STATUS_UNCOVERED` 近乎
       恒真（A1 臂 28 题里 18 题带该 check，含 `ok=True` 的 T07/T59/T95 与范围拒答 T78）。
       把它当阻断缺陷，会经 `repair.DISPATCH` 映射成 `supplement_answer`（不需要新证据
       的重写指令），退化成 P1-2 明令禁止的「无差别重试」。
    2. 因此阻断只认 **`decisive` 要点缺失**——那才是题面真正问的定性对象；
       `required_points` 的覆盖情况仍完整保留在 `CoverageReport` 里供补答反馈与复盘，
       但不再单独触发修复。
    3. 系统模板答复一律不判结构缺陷：它不是待修复的答案。
    """
    if is_system_template(answer):
        return ()
    cov = coverage if coverage is not None else question_coverage(frame, answer)
    out: list[str] = []
    decisive_missing = any(p.kind == "decisive" and not p.covered for p in cov.points)
    if decisive_missing:
        out.append(DEFECT_MISSING_POINTS)
    if conclusion_is_vague(answer, has_evidence):
        out.append(DEFECT_VAGUE_CONCLUSION)
    return tuple(out)
