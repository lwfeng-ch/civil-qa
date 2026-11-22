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

#: 只能按「句首」判定的收束语。
#:
#: 为什么必须单列（2026-11-16 用 T46 真实答案回放取证，不是推测）：
#: `故` 放进子串匹配后，会把「**故意**或重大过失」「**事故**发生时」「**无故**」
#: 全判成 `conclusion`。实测尾部 4000 行轨迹里：`故意` 108 次、`事故` 34 次、
#: `无故` 33 次（`故障`/`缘故` 0 次）；另一道题的复现是核心句被
#: 「事故发生时未出生的胎儿，在出生后享有被扶养人生活费的请求权。」劫持
#: （`markers_in_core=["故"]`），真正的结论句反而拿不到核心位。
#: 而合法的「故…」收束句（如「故，物业还应当公示广告收入。」）`故` 必在句首，
#: 所以「句首才认」既能保留正确用法，又不吃任何复合词。
_HEAD_ONLY_MARKERS: tuple[str, ...] = ("故",)


def is_conclusion_sentence(sentence: str) -> bool:
    """该句是否是收束句（`conclusion`）。

    两条判据：
    1. 句首（跳过空白与前置标点后）命中 `_HEAD_ONLY_MARKERS` —— 覆盖「故，…」这类写法；
    2. 句中命中其余 `CONCLUSION_MARKERS` —— `综上 / 因此 / 由此 / 结论 / 可见 / 总之`
       本身不含歧义（不会被「事故 / 故意」这类词命中），保留子串匹配。

    纯函数、不含状态：`split_claims()` 与守卫共用同一份判据。
    """
    s = (sentence or "").strip()
    if not s:
        return False
    head = s.lstrip(" \t\u3000，,、：:；;。！？!?")
    if any(head.startswith(m) for m in _HEAD_ONLY_MARKERS):
        return True
    return any(m in s for m in CONCLUSION_MARKERS if m not in _HEAD_ONLY_MARKERS)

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


#: 结论句「继承紧邻论断依据」的开关。**默认关**：关时 `_support()` 的行为与
#: 改动前逐位相同（本句无引用即 unsupported），保证历史跑批可复现。
INHERIT_ENV = "CIVIL_QA_CHAIN_INHERIT"


def inherit_on(env: Mapping[str, str] | None = None) -> bool:
    """是否允许结论句继承紧邻论断的依据。默认关闭，只认显式真值字符串。"""
    src = os.environ if env is None else env
    return str(src.get(INHERIT_ENV, "")).strip().lower() in _TRUTHY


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
        elif is_conclusion_sentence(s):
            kind = "conclusion"
        elif _is_normative(s):
            kind = "claim"
        else:
            continue
        out.append(Claim(text=s, kind=kind, citations=_refs_of(s)))
    return out


def _support(
    claims: Sequence[Claim],
    existence: Mapping[str, ExistenceCheck],
    inherit: bool | None = None,
) -> list[Claim]:
    """给每条论断标 support_status。

    - 没有引用的规范性论断 → ``unsupported``（核心结论缺支持要触发修复）；
    - 引用存在性有硬错 → ``unsupported``/``partially_supported``；
    - 引用了但存在性「未比对」（unknown）→ ``partially_supported``，不当成错误。

    2026-11-16 追加：**结论句可继承紧邻论断的依据**（默认关，见 `INHERIT_ENV`）。

    为什么需要（实测，不是推测）：中文法律写作的正常形态是「依据…（带引用的论断）
    → 因此…（结论）」，结论句天然不重复贴 ``<ref/>``。原判据只认「本句内引用」，
    于是这条形态被判 ``chain:repair``（核心结论无支撑）；模型为满足它去补引用又撞上
    ``max_refs`` 上限，两轮互相踢球后 ``retry_exhausted``。T46 三次串行复测
    （v10 + 四开关 + JSON_MODE，prompt_fingerprint=8eae43e2 / 4179 字符）里
    run1/run3 的 verify 序列就是连续四次 ``['refs:5','chain:repair']`` /
    ``['refs:6','chain:repair']``，引用 5–6 条、从未超限 —— 卡点只剩「结论句自己
    不带引用」这一条写作结构。

    继承的三条硬边界（`tests/test_chain_inherit.py` 逐条钉住）：
    1. 只认**紧邻**且**自身直接成立**（supported 且自带引用）的前一条论断；
    2. 只能继承一步，**不级联**（前一条若本身是继承来的，不再往后传）；
    3. **不伪造 citations** —— 结论句确实没有引用，把前一句的引用写进来会让
       「逐句可核验」的语义失真；继承次数以 `chain:inherit:N` 记进报告 checks。
    整份答案零引用时本分支不可能成功：`verdict.py` 的 `no_citation` 分支更早打回。
    """
    on = inherit_on() if inherit is None else bool(inherit)

    # 第一步：先算**基线判定**（不继承）。继承永远只读这个数组，因此天然
    # 满足「一步、不级联」——继承出来的结果不会成为别人的依据。
    base: list[Claim] = []
    for c in claims:
        if c.kind == "disclaimer":
            base.append(replace(c, support_status="not_needed"))
            continue
        if not c.citations:
            base.append(replace(c, support_status="unsupported"))
            continue
        bad = [i for i in c.citations if i in existence and not existence[i].clean]
        unseen = [i for i in c.citations if i not in existence]
        missing = tuple(bad + unseen)
        if not missing:
            base.append(replace(c, support_status="supported"))
        elif len(missing) < len(c.citations):
            base.append(replace(c, support_status="partially_supported", missing=missing))
        else:
            base.append(replace(c, support_status="unsupported", missing=missing))

    if not on:
        return base

    # 第二步：结论句可继承**紧邻**论断的依据，方向补成双向。
    #
    # 为什么必须是双向（2026-11-16 用 T46 真实答案回放取证）：
    # 三组会话 × 各 4 轮的真实答案里，核心句**全部在 idx=0**（`prev=null`），
    # 而 `next` 是 `["claim","supported",1]` —— 即「结论句在前、带引用的论断在后」。
    # 只允许「从紧邻上一条继承」时，它在结构上永远不可能命中核心句，于是
    # `chain:repair` 每轮复现，直到 retry_exhausted。中文法律写作的另一种正常形态
    # 正是「结论先行、依据随后」，与「依据在前、因此收束」等价，不该只认一半。
    out = list(base)
    for i, c in enumerate(base):
        if c.kind != "conclusion" or c.citations or c.support_status != "unsupported":
            continue
        for j in (i - 1, i + 1):
            if not 0 <= j < len(base):
                continue
            nb = base[j]
            if nb.support_status == "supported" and nb.citations:
                out[i] = replace(c, support_status="supported")
                break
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
    # 继承计数：`_support()` 只把「无自带引用但紧邻已支撑论断」的结论句标成 supported，
    # 所以「supported 且无自带引用」的条数就是继承次数（无继承时恒为 0）。
    inherit_n = sum(1 for c in claims if c.support_status == "supported" and not c.citations)
    core = core_claim(claims)
    masking = _masking_risk(list(stripped or ()), answer_before_strip, answer)

    blocking = [e for e in existence if e.blocking]
    mismatch = [e for e in existence if e.status == EXIST_TEXT_MISMATCH]
    conflicts = [r for r in applicability if r.applicability is ApplicabilityLevel.NOT_APPLICABLE]

    # 理由必须分两层：**模型能否据此定向修改**决定它该不该阻断作答。
    #
    # hard = 模型改得动的原因（补依据 / 改引用映射 / 别用删引用掩盖结论）；
    # soft = 模型改不动的信号（适用性判定）。
    #
    # 为什么必须分开（2026-11-16 实测，T46 三次 A9 探针，v10 + 四开关 + JSON_MODE
    # + CIVIL_QA_CHAIN_INHERIT=1，prompt_fingerprint=8eae43e2 / 4179 字符）：
    # run1 的 checks 是 ['refs:4','chain:repair','chain:app:不适用']，此后每轮都挂着
    # 同一句 reason，直到 retry_exhausted。适用性冲突的输入是**检索到的条文**与题面
    # 事实的确定性比对，模型既改不了条文集合，也推翻不了判定；它唯一能做的是删掉
    # 那条引用 —— 而那会撞 no_citation（零引用）或让核心结论失去支撑。于是它必然在
    # 同一句 reason 上反复撞墙，21.5k token 换一句 84 字符模板。
    #
    # 这也与 P0-2 的立场一致：适用性判定是**检索后重排/降权信号**，不是「答案错」的
    # 判据。用一个已被实测为负的信号（88 题四项全降、T46 cover 1→0）否决作答，
    # 是端到端的净损失。故：适用性冲突降为诊断项，最多把结论压到 partial，不单独打回。
    hard: list[str] = []
    if blocking:
        hard.append("存在性不合格：" + "；".join(f"{e.article_id} {e.reason}" for e in blocking))
    if mismatch:
        hard.append("原文不一致：" + "；".join(f"{e.article_id} {e.reason}" for e in mismatch))
    if core is not None and core.kind == "conclusion" and core.support_status == "unsupported":
        hard.append("核心结论没有任何可核验引用：" + core.text[:60])
    if masking:
        hard.append("检测到「删除引用但结论未改」：不得用删引用掩盖结论缺少依据")

    soft: list[str] = []
    if conflicts:
        soft.append("适用性冲突：" + "；".join(f"{r.article_id} {r.reason}" for r in conflicts))

    if hard:
        verdict = VERDICT_REPAIR
        # 反馈里仍带上 soft：让模型知道有这条信号，但不允许它靠删引用来「修」。
        feedback = _repair_feedback(hard + soft, claims, applicability)
    elif soft:
        # 只有适用性冲突：给部分回答（pass 路径），chain:app:* 仍进 checks 供复盘。
        verdict = VERDICT_PARTIAL
        feedback = _partial_feedback(claims, applicability)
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
    if inherit_n:
        # 继承是可复核的动作，必须留痕：否则「结论句被谁支撑」在 json 里看不出来。
        checks.append(f"chain:inherit:{inherit_n}")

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
