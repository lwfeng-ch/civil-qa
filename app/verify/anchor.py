"""条文号锚定（L2）与数值锚定（L1）。

L2 是法律域的核心规则：答案中「《X法》第N条」的表述，必须同时满足
  (1) 该法现行有效（时效守卫单独处理）
  (2) 该条号真实存在于现行文本
  (3) 该条出现在本轮证据池中
三者缺一，即为条文幻觉或悬空引用。

判定语义必须区分三种形态，否则会大面积误杀：
  - 外部引用断言 「《民法典》第577条规定…」 -> 严格锚定
  - 条文内部转引 「依照本法第五百零九条…」   -> 豁免（这是原文内容，不是模型主张）
  - 泛指          「根据合同编相关规定」     -> 不触发，计入「无锚定论断」
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from ..corpus.cn_number import article_id, cn_to_int
from .repeal import check_law, normalize_law_name

_NUM = r"(?:[0-9]+|[一二三四五六七八九十百千零〇两]+)"
# 兼容三种写法：《民法典》第577条 / 《民法典》#第577条 / 《民法典》第五百七十七条
STRICT_RE = re.compile(rf"《([^》]{{2,40}})》\s*[#＃]?\s*第?\s*({_NUM})\s*条")
BARE_RE = re.compile(rf"第\s*({_NUM})\s*条")
INTERNAL_PREFIX = ("本法", "本编", "本章", "本节", "该条", "前条")


@dataclass
class Ref:
    raw: str
    law: str | None
    no: int
    kind: str  # strict | bare
    start: int = 0
    end: int = 0

    @property
    def id(self) -> str | None:
        if not self.law:
            return None
        return article_id(normalize_law_name(self.law), self.no)


@dataclass
class RefCheck:
    ref: Ref
    status: str  # ok | not_in_law | not_in_evidence | repealed | law_mismatch
    message: str = ""

    @property
    def blocking(self) -> bool:
        """编造条号、引用废止法 -> 必须打回；悬空引用 -> 先剥离。"""
        return self.status in {"not_in_law", "repealed", "law_mismatch"}


def _to_int(token: str) -> int | None:
    try:
        return cn_to_int(token)
    except ValueError:
        return None


def _owner_law(retriever, no: int) -> str | None:
    """该条号唯一归属的法简称；不存在、多法同号、检索器无此能力一律返回 None。

    校验层只依赖只读接口，因此必须容忍鸭子类型检索器（测试桩可能只实现
    `exists` / `get` / `by_no`）：缺 `law_of_no` 时退回**主法兼容视图**，
    行为与改造前等价。硬依赖新方法会让所有既有桩对象直接崩掉，
    那是把「校验可复现」换成「校验只在新对象上可跑」。
    """
    fn = getattr(retriever, "law_of_no", None)
    if callable(fn):
        try:
            return fn(no)
        except Exception:  # noqa: BLE001 反查失败不得让校验层崩掉
            return None
    by_no = getattr(retriever, "by_no", None) or {}
    art = by_no.get(no)
    if art is None:
        return None
    abbr = (getattr(art, "law_abbr", "") or "").strip().strip("《》")
    return abbr or None


def _owners_of_no(retriever, no: int) -> list[str]:
    """该条号在语料中出现的全部法简称；能力缺失时退回单归属判断。"""
    fn = getattr(retriever, "laws_of_no", None)
    if callable(fn):
        try:
            return [str(x) for x in fn(no)]
        except Exception:  # noqa: BLE001
            return []
    owner = _owner_law(retriever, no)
    return [owner] if owner else []


def _article_by_no(retriever, no: int):
    """按条号取条文（主法优先、多法同号不猜）；能力缺失时退回 `by_no` 视图。"""
    fn = getattr(retriever, "article_by_no", None)
    if callable(fn):
        try:
            return fn(no)
        except Exception:  # noqa: BLE001
            return None
    by_no = getattr(retriever, "by_no", None) or {}
    return by_no.get(no)


def extract_refs(text: str) -> list[Ref]:
    refs: list[Ref] = []
    strict_spans: list[tuple[int, int]] = []
    for m in STRICT_RE.finditer(text):
        no = _to_int(m.group(2))
        if no is None:
            continue
        refs.append(
            Ref(raw=m.group(0), law=m.group(1), no=no, kind="strict", start=m.start(), end=m.end())
        )
        strict_spans.append((m.start(), m.end()))

    for m in BARE_RE.finditer(text):
        if any(s <= m.start() < e for s, e in strict_spans):
            continue
        prefix = text[max(0, m.start() - 4) : m.start()]
        if any(p in prefix for p in INTERNAL_PREFIX):
            continue
        no = _to_int(m.group(1))
        if no is None:
            continue
        refs.append(Ref(raw=m.group(0), law=None, no=no, kind="bare", start=m.start(), end=m.end()))
    return refs


def check_ref(ref: Ref, retriever, evidence_ids: set[str]) -> RefCheck:
    law_raw = ref.law or ""
    law = normalize_law_name(law_raw) if law_raw else ""

    if law:
        hit = check_law(law)
        if hit:
            return RefCheck(ref, "repealed", hit.message())

    if ref.kind == "strict" and law and not retriever.exists(law, ref.no):
        # 「该条号实际属于哪部法」必须跨法反查。`by_no` 只是**主法兼容视图**：
        # 多法语料下它只含民法典，用它判「张冠李戴」会把单行法条文误判成别法条文，
        # 也就是误杀真实存在的引用。`law_of_no` 在多法同号时返回 None，此时不下断言。
        owner = _owner_law(retriever, ref.no)
        if owner is not None and owner != law:
            return RefCheck(
                ref,
                "law_mismatch",
                f"《{law}》第{ref.no}条不存在；该条号实际属于《{owner}》，属张冠李戴。",
            )
        return RefCheck(
            ref, "not_in_law", f"《{law}》第{ref.no}条在现行有效文本中不存在，疑似编造条文号。"
        )

    target = ref.id
    if ref.kind == "bare" and not law:
        # 未写明法律名时，按现行语料中的条号反查，避免一律假定为民法典
        # 先按主法（民法典）取；取不到时仅当该条号在全语料唯一才回退，
        # 多法同号返回 None——宁可不判，也不把「猜是民法典」写成判定。
        art = _article_by_no(retriever, ref.no)
        if art is None:
            owners = _owners_of_no(retriever, ref.no)
            if len(owners) > 1:
                return RefCheck(
                    ref,
                    "not_in_law",
                    f"第{ref.no}条在《{'》《'.join(owners)}》中同号存在，未点名法律时无法唯一确定。",
                )
            return RefCheck(ref, "not_in_law", f"第{ref.no}条在现行语料中不存在，疑似编造条文号。")
        ref.law = art.law_abbr
        target = art.id
    if target is None or target not in evidence_ids:
        return RefCheck(
            ref, "not_in_evidence", f"引用 {target or ref.raw} 未出现在本轮证据池中，属悬空引用。"
        )
    return RefCheck(ref, "ok")


# ------------------------- L1 数值锚定 -------------------------

NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万元|元|个月|月|日|天|年|%|％|倍|周岁|岁|块|万)")

_UNIT_BASE = {
    "元": ("money", 1.0),
    "万元": ("money", 10000.0),
    "日": ("day", 1.0),
    "天": ("day", 1.0),
    "%": ("ratio", 1.0),
    "％": ("ratio", 1.0),
    "倍": ("times", 1.0),
    "个月": ("day", 30.0),
    "月": ("day", 30.0),
    "年": ("day", 365.0),
    "周岁": ("age", 1.0),
    "岁": ("age", 1.0),
    "块": ("money", 1.0),
    # `万` 必须排在 `万元` 之后：正则交替是 leftmost-first，若在前，
    # `100万元` 会先匹配成 `100万` 再残留一个「元」。
    "万": ("money", 10000.0),
}


def _canon(v: float, unit: str) -> tuple[str, float] | None:
    base = _UNIT_BASE.get(unit)
    if not base:
        return None
    return base[0], v * base[1]


def extract_numbers(text: str) -> list[tuple[str, tuple[str, float]]]:
    out: list[tuple[str, tuple[str, float]]] = []
    for m in NUM_RE.finditer(text):
        try:
            v = float(m.group(1))
        except ValueError:
            continue
        c = _canon(v, m.group(2))
        if c:
            out.append((m.group(0), c))
    return out


#: 题面数字豁免开关（P-3，默认关）。
#:
#: 背景（2026-12-13 复算，见 `docs/specs/2026-12-13-系统优化升级执行计划.md` 的 M5）：
#: 对抗题 T93「诉讼时效不是两年吗？我这笔 2019 年的借款…」的正确答案必须否定题面数字，
#: 而题面数字不在任何条文里，于是被判 `number_anchor_failed` 打回一次。
#: **但根因与文档假设不同**：当时 `NUM_RE` 的单位表有「周岁」却没有「岁」「块」，
#: 题面写「13 岁」「6000 块」抽不出数值；模型在答案里改写成「13 周岁」「6000 元」
#: 后抽取成功，而条文正文用中文数字（「八周岁」）→ 判无出处。
#: 2026-12-15 已补「岁」「块」「万」到单位表；开关与单位表修正组合后可覆盖
#: T01/T58 类。单独开本开关仍只覆盖 T93 类，且默认关。
NUMBER_EXEMPT_ENV = "CIVIL_QA_NUMBER_QUESTION_EXEMPT"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def question_number_exempt_on(env=None) -> bool:
    """题面数字豁免开关是否打开。默认关，只认显式真值字符串。"""
    if env is None:
        import os

        env = os.environ
    return str(env.get(NUMBER_EXEMPT_ENV, "")).strip().lower() in _TRUTHY


def check_numbers(
    answer: str,
    cited_texts: list[str],
    rel_tol: float = 0.01,
    question: str = "",
    exempt_question_numbers: bool | None = None,
) -> list[str]:
    """返回未能在被引条文中找到出处的数值（原始写法）。

    P-3（2026-12-13，默认关）：`exempt_question_numbers` 为真时，**同时出现在
    question 里、且量纲与数值都一致**的数值不参与锚定——它们来自用户输入，
    不是模型编造。默认值取环境开关 `CIVIL_QA_NUMBER_QUESTION_EXEMPT`，
    未设即关闭，关闭态行为与改动前逐位相同。

    豁免范围刻意收窄到「题面也存在同一数值」这一个条件：
    只看单位不看数值会放过「题面说两年、答案编个三年」的真编造。
    """
    corpus = "".join(cited_texts)
    available = [c for _, c in extract_numbers(corpus)]
    exempt: list[tuple[str, float]] = []
    if exempt_question_numbers is None:
        exempt_question_numbers = question_number_exempt_on()
    if exempt_question_numbers and question:
        exempt = [c for _, c in extract_numbers(question)]
    missing: list[str] = []
    for raw, (unit, val) in extract_numbers(answer):
        ok = False
        for u, v in available:
            if u != unit:
                continue
            if abs(v - val) <= max(rel_tol * max(abs(val), 1e-9), 1e-9):
                ok = True
                break
        if not ok and exempt:
            # 题面里存在同量纲、**严格同值** → 判定为「引用用户输入」，不记缺失。
            #
            # 为什么这里用严格相等、不复用 `rel_tol`（2026-12-13 实施实测）：
            # `_canon` 把「年」按 ×365 折算成「日」，于是 2019年 = 736935 日，
            # `rel_tol=0.01` 的容差 = ±7369 日 ≈ **±20 年**——「题面 2019年、
            # 答案 2025年」会被判为同值。若豁免沿用它，A3 假设（豁免不放过真编造）
            # 立刻失守。故豁免一律按规范值严格相等比对。
            # ⚠️ 既有 `available` 那一路的容差口径**不动**：那是改动前就存在的
            # 行为（「年」量纲上 ±20 年同值），属方案外问题，已单列报告。
            for u, v in exempt:
                if u != unit:
                    continue
                if v == val:
                    ok = True
                    break
        if not ok:
            missing.append(raw)
    return missing


@dataclass
class AnchorReport:
    checks: list[RefCheck] = field(default_factory=list)
    blocking: list[RefCheck] = field(default_factory=list)
    dangling: list[RefCheck] = field(default_factory=list)
    ok: list[RefCheck] = field(default_factory=list)
    missing_numbers: list[str] = field(default_factory=list)
    fact_number_count: int = 0
    source_number_count: int = 0
    money_number_count: int = 0
    money_error: str = ""


def run_anchor(
    answer: str,
    retriever,
    evidence_ids: set[str],
    cited_ids: list[str] | None = None,
    number_anchor: bool = True,
    question: str = "",
) -> AnchorReport:
    report = AnchorReport()
    for ref in extract_refs(answer):
        chk = check_ref(ref, retriever, evidence_ids)
        report.checks.append(chk)
        if chk.blocking:
            report.blocking.append(chk)
        elif chk.status == "not_in_evidence":
            report.dangling.append(chk)
        else:
            report.ok.append(chk)

    if number_anchor:
        ids = cited_ids if cited_ids is not None else [c.ref.id for c in report.ok if c.ref.id]
        texts = []
        sources: dict[str, str] = {}
        for i in ids:
            art = retriever.get(i) if i else None
            if art is not None:
                texts.append(art.text)
                if i and getattr(art, "id", None) == i:
                    sources[i] = art.text
        # P-3：题面文本必须传下来，否则「题面数字豁免」无从判定。
        # `question` 默认空串 ⇒ 豁免条件不成立 ⇒ 关闭态与改动前逐位相同。
        if os.getenv("CIVIL_QA_FOCUSED") == "1" and os.getenv("CIVIL_QA_FAIR", "").strip().lower() in _TRUTHY:
            from .fact_numbers import reconcile

            grounded = os.getenv("CIVIL_QA_GROUNDED") == "1"
            if grounded:
                from .grounded_money import check_money
                from .grounded_numbers import unmatched

                # Preserve every offset and the original reply. Only an independently
                # proven calculation is excluded from the generic number check.
                valid_ids = {c.ref.id for c in report.ok}
                sources = {k: text for k, text in sources.items() if k in valid_ids and k in evidence_ids}
                answer, report.money_number_count, report.money_error = check_money(answer, question, sources)
                report.missing_numbers = unmatched(answer, sources, NUM_RE)
            else:
                report.missing_numbers = check_numbers(answer, texts, exempt_question_numbers=False)
            if report.missing_numbers:
                fact_question = question
                if grounded:
                    from .grounded_numbers import question_for_facts

                    fact_question = question_for_facts(question, NUM_RE)
                reconcile(answer, fact_question, report, sources, NUM_RE)
                if grounded and report.missing_numbers:
                    from .grounded_numbers import reconcile_numbers

                    reconcile_numbers(answer, fact_question, report, sources, NUM_RE)
        else:
            report.missing_numbers = check_numbers(answer, texts, question=question)
    return report
