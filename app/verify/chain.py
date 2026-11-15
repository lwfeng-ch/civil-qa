"""三层引用核验（P0-3）：① 存在性 ② 适用性 ③ 论证一致性。

三层各自能判什么、不许做什么：

1. **存在性**：法名是否与该条归属一致、条号是否存在于现行文本、引用片段是否与语料
   原文一致、是否引用了已废止法律。四项全部由代码判定，**不采信模型自评**。
2. **适用性**：直接复用 ``app.applicability`` 的确定性判定（年龄→行为能力、主体/场景/
   构成要件按条文正文命中）。题面事实不明一律 unknown，绝不判「不适用」。
3. **论证一致性**：把答案拆成 conclusion / claim / disclaimer，逐条做
   claim→citation 映射并给 ``support_status``。

两条硬纪律写死在 ``run_chain`` 的判据里，并且有测试守着：

- **任何一层不合格都不整份作废**：只产出 ``repair``（定向修复）或 ``partial``（部分回答）；
- **不许用删引用掩盖答案错误**：若调用方剥离过引用（``stripped``）而核心结论一字未改，
  报 ``masking_risk`` 并要求补正当依据，而不是让「删掉」生效。

默认关：``CIVIL_QA_CITATION_CHAIN`` 未设真值时 ``switch_on()`` 为假，``run_chain`` 首支
返回 ``enabled=False`` 的报告，``verdict.py`` 的挂钩不写任何 checks、不改任何正文，
行为逐位等于改动前（反事实守卫见 ``tests/test_citation_chain.py``）。
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from ..applicability.facts import extract_facts
from ..applicability.matcher import evaluate as evaluate_applicability
from ..applicability.schema import ApplicabilityLevel, ApplicabilityResult
from .anchor import extract_refs
from .repeal import check_law, normalize_law_name

#: 显式开关。默认关闭：关闭时本模块不产生任何判定，也不影响验收结论。
SWITCH_ENV = "CIVIL_QA_CITATION_CHAIN"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

# ---------------- 存在性状态 ----------------
EXIST_OK = "ok"
EXIST_UNKNOWN = "unknown"
EXIST_NOT_IN_LAW = "not_in_law"
EXIST_REPEALED = "repealed"
EXIST_TEXT_MISMATCH = "text_mismatch"

#: 只有「条号/法名/已废止」算作硬的引用错误；原文片段取不到一律记 unknown。
_BLOCKING = frozenset({EXIST_NOT_IN_LAW, EXIST_REPEALED})

# ---------------- 三层结论 ----------------
VERDICT_OK = "ok"
VERDICT_PARTIAL = "partial"
VERDICT_REPAIR = "repair"

#: 结论标记。只收显式的收束语，不收「应当/可以」这类随处出现的模态词——
#: 用模态词当结论标记，等于把半个答案都认成「核心结论」，核心判定就失去意义。
CONCLUSION_MARKERS: tuple[str, ...] = ("综上", "因此", "由此", "结论", "故", "可见", "总之")

#: 规范性论断词表（用于把句子分成「需要依据」和「不需要依据」两类）。
NORMATIVE_TERMS: tuple[str, ...] = (
    "应当", "可以", "有权", "无权", "属于", "承担", "赔偿", "返还",
    "无效", "有效", "成立", "不成立", "不得", "归于", "归", "须",
)

#: 免责声明 / 拒答话术：不需要引用支撑，单列一类，不参与「缺依据」统计。
NON_NORMATIVE_HINTS: tuple[str, ...] = (
    "不构成法律意见",
    "以上内容基于公开法条",
    "本系统不对此问题作答",
    "基准于现行语料",
    "请咨询执业律师",
)

_TAG_RE = re.compile(r'<ref\s+id="([^"]+)"\s*/?>')
_SENT_SPLIT = re.compile(r"(?<=[。；！？\n])")
_NORM_STRIP = re.compile(r"[\s\u3000《》「」『』、，。；：！？<>/\"']")


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    """开关是否打开。默认关闭，且只认显式真值字符串。"""
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def _norm(text: str) -> str:
    """去空白与标点后比较：原文一致性只比「字」，不比排版。"""
    return _NORM_STRIP.sub("", text or "")


def _fetch(retriever, article_id: str):
    """取条文对象。检索器没有该能力或抛错时返回 None（不得让核验层崩掉）。"""
    fn = getattr(retriever, "get", None)
    if not callable(fn) or not article_id:
        return None
    try:
        return fn(article_id)
    except Exception:  # noqa: BLE001 取条文失败不得让整份核验抛错
        return None


# ---------------- 第 1 层：存在性 ----------------


@dataclass(frozen=True)
class ExistenceCheck:
    """单条引用的存在性判定。三项可判字段各自独立，便于定位是哪一项不合格。"""

    article_id: str
    law: str = ""
    article_no: int = 0
    status: str = EXIST_UNKNOWN
    law_name_ok: bool | None = None
    text_consistent: bool | None = None
    evidence: tuple[str, ...] = ()
    reason: str = ""

    @property
    def blocking(self) -> bool:
        return self.status in _BLOCKING

    @property
    def clean(self) -> bool:
        return self.status == EXIST_OK

    def to_dict(self) -> dict:
        return {
            "article_id": self.article_id,
            "law": self.law,
            "article_no": self.article_no,
            "status": self.status,
            "law_name_ok": self.law_name_ok,
            "text_consistent": self.text_consistent,
            "evidence": list(self.evidence),
            "reason": self.reason,
        }


def _text_consistent(snippet: str, body: str) -> bool | None:
    """引用片段是否出自被引条文原文。片段为空或原文取不到 → None（无法比对）。"""
    snip = _norm(snippet).strip("。…")
    full = _norm(body)
    if not snip or not full:
        return None
    return snip in full


def check_existence(citations: Sequence[object], retriever) -> list[ExistenceCheck]:
    """逐条判定存在性：已废止 > 条号/法名不符 > 原文不一致 > 通过。"""
    out: list[ExistenceCheck] = []
    for c in citations or ():
        aid = str(getattr(c, "article_id", "") or "")
        law = str(getattr(c, "law", "") or "")
        try:
            no = int(getattr(c, "article_no", 0) or 0)
        except (TypeError, ValueError):
            no = 0
        snippet = str(getattr(c, "snippet", "") or "")

        hit = check_law(law) if law else None
        if hit is not None:
            out.append(
                ExistenceCheck(aid, law, no, EXIST_REPEALED, None, None, (hit.message(),), hit.message())
            )
            continue

        art = _fetch(retriever, aid)
        if art is None:
            out.append(
                ExistenceCheck(
                    aid,
                    law,
                    no,
                    EXIST_UNKNOWN,
                    None,
                    None,
                    (),
                    "检索器未提供该条文原文，存在性未比对（记 unknown，不判不合格）",
                )
            )
            continue

        body = str(getattr(art, "text", "") or "")
        abbr = normalize_law_name(str(getattr(art, "law_abbr", "") or getattr(art, "law", "") or ""))
        law_name_ok = (not law) or normalize_law_name(law) == abbr
        consistent = _text_consistent(snippet, body)
        evidence = (body[:80].replace("\n", " "),)
        if consistent is False:
            out.append(
                ExistenceCheck(
                    aid,
                    law,
                    no,
                    EXIST_TEXT_MISMATCH,
                    law_name_ok,
                    consistent,
                    evidence,
                    "引用片段与被引条文原文不一致：不得改写条文内容",
                )
            )
        elif not law_name_ok:
            out.append(
                ExistenceCheck(
                    aid,
                    law,
                    no,
                    EXIST_NOT_IN_LAW,
                    law_name_ok,
                    consistent,
                    evidence,
                    f"法名与归属不符（标注为《{law}》，语料归属为《{abbr}》）",
                )
            )
        else:
            out.append(
                ExistenceCheck(
                    aid,
                    law,
                    no,
                    EXIST_OK,
                    law_name_ok,
                    consistent,
                    evidence,
                    "法名与条号一致，原文已比对" if consistent else "法名与条号一致，原文片段为空未比对",
                )
            )
    return out


# ---------------- 第 2 层：适用性 ----------------


def check_applicability(
    question: str,
    citations: Sequence[object],
    retriever,
) -> list[ApplicabilityResult]:
    """复用 ``app.applicability.evaluate``：确定性规则，事实不明记 unknown。

    单条判定异常降级为「信息不足」而不是「不适用」：异常不能变成降权理由。
    """
    facts = extract_facts(question or "")
    out: list[ApplicabilityResult] = []
    for c in citations or ():
        aid = str(getattr(c, "article_id", "") or "")
        art = _fetch(retriever, aid)
        text = str(getattr(art, "text", "") or "") if art is not None else ""
        if not text:
            text = str(getattr(c, "snippet", "") or "")
        if not text:
            out.append(
                ApplicabilityResult(
                    article_id=aid,
                    applicability=ApplicabilityLevel.INSUFFICIENT,
                    reason="无条文原文可判定，记信息不足（不降权、不删除候选）",
                )
            )
            continue
        try:
            out.append(evaluate_applicability(aid, text, facts))
        except Exception:  # noqa: BLE001 单条异常不得掀翻整批判定
            out.append(
                ApplicabilityResult(
                    article_id=aid,
                    applicability=ApplicabilityLevel.INSUFFICIENT,
                    reason="适用性判定异常，按信息不足处理（不降权、不删除候选）",
                )
            )
    return out


# ---------------- 第 3 层：论证一致性 ----------------


@dataclass(frozen=True)
class Claim:
    """答案中的一条论断。``kind``：conclusion / claim / disclaimer。"""

    text: str
    kind: str = "claim"
    citations: tuple[str, ...] = ()
    support_status: str = "not_needed"
    missing: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "kind": self.kind,
            "citations": list(self.citations),
            "support_status": self.support_status,
            "missing": list(self.missing),
        }


def _refs_of(sentence: str) -> tuple[str, ...]:
    """句内引用：``<ref id="…"/>`` 标签 + 「《X法》第N条」两种写法都算。"""
    ids = list(_TAG_RE.findall(sentence or ""))
    for ref in extract_refs(sentence or ""):
        if ref.id and ref.id not in ids:
            ids.append(ref.id)
    return tuple(ids)


def _is_normative(sentence: str) -> bool:
    return any(t in sentence for t in NORMATIVE_TERMS)


def split_claims(answer: str) -> list[Claim]:
    """把答案拆成论断序列。只拆句子、只标类型，不做任何法律判断。"""
    body = answer or ""
    if not body.strip():
        return []
    out: list[Claim] = []
    for raw in _SENT_SPLIT.split(body):
        s = (raw or "").strip()
        if not s:
            continue
        if any(h in s for h in NON_NORMATIVE_HINTS):
            kind = "disclaimer"
        elif any(m in s for m in CONCLUSION_MARKERS):
            kind = "conclusion"
        elif _is_normative(s):
            kind = "claim"
        else:
            continue
        out.append(Claim(text=s, kind=kind, citations=_refs_of(s)))
    return out


def _support(claims: Sequence[Claim], existence: Mapping[str, ExistenceCheck]) -> list[Claim]:
    """给每条论断标 support_status。

    - 没有引用的规范性论断 → ``unsupported``（核心结论缺支持要触发修复）；
    - 引用存在性有硬错 → ``unsupported``/``partially_supported``；
    - 引用了但存在性「未比对」（unknown）→ ``partially_supported``，不当成错误。
    """
    out: list[Claim] = []
    for c in claims:
        if c.kind == "disclaimer":
            out.append(replace(c, support_status="not_needed"))
            continue
        if not c.citations:
            out.append(replace(c, support_status="unsupported"))
            continue
        bad = [i for i in c.citations if i in existence and not existence[i].clean]
        unseen = [i for i in c.citations if i not in existence]
        missing = tuple(bad + unseen)
        if not missing:
            out.append(replace(c, support_status="supported"))
        elif len(missing) < len(c.citations):
            out.append(replace(c, support_status="partially_supported", missing=missing))
        else:
            out.append(replace(c, support_status="unsupported", missing=missing))
    return out


def core_claim(claims: Sequence[Claim]) -> Claim | None:
    """核心结论：优先带收束语的第一句，否则第一条规范性论断，否则 None。"""
    for c in claims:
        if c.kind == "conclusion":
            return c
    for c in claims:
        if c.kind == "claim":
            return c
    return None


def _core_text(answer: str) -> str:
    core = core_claim(split_claims(answer))
    return _norm(core.text) if core is not None else ""


def _masking_risk(stripped: Sequence[str], answer_before: str | None, answer_after: str) -> bool:
    """「删了引用但结论没改」= 用删引用掩盖结论缺依据。

    只看两个可核对的事实：剥离确实发生过（``stripped`` 非空），且核心结论句子
    在剥离前后逐字相同（去标点后归一比较）。结论改了就不再判风险——改结论是
    正当修法，删引用不是。
    """
    if not stripped:
        return False
    after = _core_text(answer_after)
    if not after:
        return False
    if answer_before is None:
        return True
    return _core_text(answer_before) == after


def _repair_feedback(
    reasons: Sequence[str],
    claims: Sequence[Claim],
    applicability: Sequence[ApplicabilityResult],
) -> str:
    lines = ["［三层核验反馈］以下问题**定向修正**即可，不需要推翻整份答案："]
    lines += [f"- {r}" for r in reasons]
    unsupported = [c for c in claims if c.support_status == "unsupported" and c.kind != "disclaimer"]
    if unsupported:
        lines.append("缺少可核验依据的论断（补引用，或改写该论断；**不得只删引用而保留结论**）：")
        lines += [f"  · {c.text[:80]}" for c in unsupported[:5]]
    soft = [
        r
        for r in applicability
        if r.applicability
        in {ApplicabilityLevel.NOT_APPLICABLE, ApplicabilityLevel.POSSIBLE, ApplicabilityLevel.INSUFFICIENT}
    ]
    if soft:
        lines.append("适用性提示（仅作检索后重排信号，**未删除任何候选**；信息不足≠不适用）：")
        lines += [f"  · {r.article_id}：{r.applicability.value}（{r.reason[:80]}）" for r in soft[:5]]
    lines.append(
        "纪律：① 结论、依据、适用条件、责任后果都不得删除；② 已能支持的结论不得改写成「取决于…」；"
        "③ 不得通过删掉引用标注来绕过核验。"
    )
    return "\n".join(lines)


def _partial_feedback(claims: Sequence[Claim], applicability: Sequence[ApplicabilityResult]) -> str:
    hard = [c for c in claims if c.support_status in {"unsupported", "partially_supported"}]
    lines = ["［三层核验反馈］核心结论已有依据，以下非核心论断依据不全（可补引用，不强制打回）："]
    lines += [f"- {c.text[:80]}（{c.support_status}）" for c in hard[:5]]
    bad = [r for r in applicability if r.applicability is ApplicabilityLevel.NOT_APPLICABLE]
    if bad:
        lines.append("适用性提示（未删除候选）：" + "；".join(f"{r.article_id}不适用" for r in bad[:5]))
    return "\n".join(lines)


@dataclass
class ChainReport:
    """三层核验结果。``verdict`` 只有 ok / partial / repair 三态，**没有 reject**。"""

    enabled: bool = False
    verdict: str = VERDICT_OK
    existence: list[ExistenceCheck] = field(default_factory=list)
    applicability: list[ApplicabilityResult] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    core_kind: str = ""
    core_status: str = ""
    masking_risk: bool = False
    feedback: str = ""
    checks: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "verdict": self.verdict,
            "existence": [e.to_dict() for e in self.existence],
            "applicability": [a.to_dict() for a in self.applicability],
            "claims": [c.to_dict() for c in self.claims],
            "core_kind": self.core_kind,
            "core_status": self.core_status,
            "masking_risk": self.masking_risk,
            "feedback": self.feedback,
            "checks": list(self.checks),
        }


def run_chain(
    question: str,
    answer: str,
    citations: Sequence[object],
    retriever,
    stripped: Sequence[str] = (),
    answer_before_strip: str | None = None,
    enabled: bool | None = None,
) -> ChainReport:
    """跑三层核验。开关关时返回 ``enabled=False`` 的空报告（不产生任何判定）。"""
    on = switch_on() if enabled is None else bool(enabled)
    if not on:
        return ChainReport(enabled=False)

    existence = check_existence(citations, retriever)
    applicability = check_applicability(question, citations, retriever)
    emap = {e.article_id: e for e in existence}
    claims = _support(split_claims(answer), emap)
    core = core_claim(claims)
    masking = _masking_risk(list(stripped or ()), answer_before_strip, answer)

    blocking = [e for e in existence if e.blocking]
    mismatch = [e for e in existence if e.status == EXIST_TEXT_MISMATCH]
    conflicts = [r for r in applicability if r.applicability is ApplicabilityLevel.NOT_APPLICABLE]

    reasons: list[str] = []
    if blocking:
        reasons.append("存在性不合格：" + "；".join(f"{e.article_id} {e.reason}" for e in blocking))
    if mismatch:
        reasons.append("原文不一致：" + "；".join(f"{e.article_id} {e.reason}" for e in mismatch))
    if conflicts:
        reasons.append("适用性冲突：" + "；".join(f"{r.article_id} {r.reason}" for r in conflicts))
    if core is not None and core.kind == "conclusion" and core.support_status == "unsupported":
        reasons.append("核心结论没有任何可核验引用：" + core.text[:60])
    if masking:
        reasons.append("检测到「删除引用但结论未改」：不得用删引用掩盖结论缺少依据")

    if reasons:
        verdict = VERDICT_REPAIR
        feedback = _repair_feedback(reasons, claims, applicability)
    elif core is not None and core.support_status != "supported":
        verdict = VERDICT_PARTIAL
        feedback = _partial_feedback(claims, applicability)
    elif any(c.support_status in {"unsupported", "partially_supported"} for c in claims if c.kind != "disclaimer"):
        verdict = VERDICT_PARTIAL
        feedback = _partial_feedback(claims, applicability)
    else:
        verdict = VERDICT_OK
        feedback = ""

    checks = [f"chain:{verdict}"]
    checks += [f"chain:existence:{e.status}" for e in blocking + mismatch]
    checks += [f"chain:app:{r.applicability.value}" for r in conflicts]
    if masking:
        checks.append("chain:masking_risk")

    return ChainReport(
        enabled=True,
        verdict=verdict,
        existence=existence,
        applicability=applicability,
        claims=claims,
        core_kind=core.kind if core is not None else "",
        core_status=core.support_status if core is not None else "",
        masking_risk=masking,
        feedback=feedback,
        checks=checks,
    )
