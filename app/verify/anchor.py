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
        known = retriever.by_no.get(ref.no)
        if known is not None and known.law_abbr.strip("《》") != law:
            return RefCheck(
                ref,
                "law_mismatch",
                f"《{law}》第{ref.no}条不存在；该条号实际属于《{known.law}》，属张冠李戴。",
            )
        return RefCheck(
            ref, "not_in_law", f"《{law}》第{ref.no}条在现行有效文本中不存在，疑似编造条文号。"
        )

    target = ref.id
    if ref.kind == "bare" and not law:
        # 未写明法律名时，按现行语料中的条号反查，避免一律假定为民法典
        art = retriever.by_no.get(ref.no)
        if art is None:
            return RefCheck(ref, "not_in_law", f"第{ref.no}条在现行语料中不存在，疑似编造条文号。")
        ref.law = art.law_abbr
        target = art.id
    if target is None or target not in evidence_ids:
        return RefCheck(
            ref, "not_in_evidence", f"引用 {target or ref.raw} 未出现在本轮证据池中，属悬空引用。"
        )
    return RefCheck(ref, "ok")


# ------------------------- L1 数值锚定 -------------------------

NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万元|元|个月|月|日|天|年|%|％|倍|周岁)")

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


def check_numbers(answer: str, cited_texts: list[str], rel_tol: float = 0.01) -> list[str]:
    """返回未能在被引条文中找到出处的数值（原始写法）。"""
    corpus = "".join(cited_texts)
    available = [c for _, c in extract_numbers(corpus)]
    missing: list[str] = []
    for raw, (unit, val) in extract_numbers(answer):
        ok = False
        for u, v in available:
            if u != unit:
                continue
            if abs(v - val) <= max(rel_tol * max(abs(val), 1e-9), 1e-9):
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


def run_anchor(
    answer: str,
    retriever,
    evidence_ids: set[str],
    cited_ids: list[str] | None = None,
    number_anchor: bool = True,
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
        for i in ids:
            art = retriever.get(i) if i else None
            if art is not None:
                texts.append(art.text)
        report.missing_numbers = check_numbers(answer, texts)
    return report
