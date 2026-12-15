"""S1/S2 支撑判据：把「引用是否支撑这句话」变成可测的确定性规则（默认关）。

为什么需要它
------------
`app/verify/chain.py` 的 `_support()` 判 `supported` 的唯一依据是引用**存在性** clean
（`chain.py:411-419`），从不判断条文正文是否支撑该句论断。2026-11-24 用真实 `Verifier`
跑的四个探针（`reports/诊断-校验层为何拦不住答非所问-2026-11-24.md`）：

    探针 B（引池内第 11/58 条 + 空泛元话术） -> pass，chain:ok
    探针 C（引正确的第 586/587 条）          -> pass，chain:partial
    探针 D（帮工受伤却引第 1199 条教育机构）  -> pass，chain:partial
    探针 E（正确引第 1192 条帮工责任）        -> pass，chain:partial

D 与 E 同结论说明该层对语义对错零判别力；B 拿到 ok 说明最该拦的形态被放行。
本模块补的正是缺失的那一项 `support(s, c)`：论断 s 是否被引用 c 的正文支撑。

两条判据（都是确定性的，不做法律判断）
------------------------------------
S1 二元组覆盖率：把论断与被引条文都转成中文二元组集合，算 `|c∩t| / |c|`，
   低于阈值即判「无支撑」。阈值默认 0.10，由真实跑批产物标定（见下）。
S2 元话术识别：答案带了引用，却**抽不出任何非免责论断** -> 判「空泛答案」。
   `chain.split_claims()` 只认 disclaimer / conclusion / `_is_normative`，元话术如
   「请结合具体事实对照条文适用」全部被丢弃，于是 claims 为空，`run_chain` 无 hard、
   无 unsupported，直接 `chain:ok`。这就是「越空洞越容易过」的机制。

阈值怎么来的（零额度标定，不是拍脑袋）
------------------------------------
产物 `reports/eval-v5-default-full-2026-11-24.json`（100 题，100/100 有 answer 正文）：
    带引用的论断 275 条；覆盖率 mean 0.512 / median 0.522 / p10 0.200 / min 0.053
    th 0.10 -> 命中 6/275 条论断（2.2%）、 5/92 题（5.4%）
    th 0.15 -> 15/275（5.5%）、14/92 题（15.2%）
    th 0.30 -> 48/275（17.5%）、34/92 题（37.0%）
法律场景误杀直接损害可用性，故取最保守的 0.10（只动 5.4% 的题）。

四条纪律
--------
1. **默认关**：`CIVIL_QA_SUPPORT_GATE` 未设真值时 `switch_on()` 为假，本模块不参与判定；
2. **只产出信号，不做法律判断**：条文是否适用于本案是 `app.applicability` 的事，不在这里判；
3. **不改 `chain` 既有口径**：本模块独立，避免污染历史跑batch 的可比性；
4. **不采信模型自评**：Self-Correction Bench 报 64.5% 盲区，自纠无效，判据全部是程序规则。
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from .chain import split_claims

#: 显式开关。默认关闭：关闭时 `evaluate_support()` 不发任何判定、`flagged` 恒为 False。
SWITCH_ENV = "CIVIL_QA_SUPPORT_GATE"
#: 覆盖率阈值覆盖（0,1] 之外的值一律退回默认，避免「设成 0 就全部放过」这种沉默失效。
THRESHOLD_ENV = "CIVIL_QA_SUPPORT_MIN_COVER"
#: 由真实跑批标定的保守默认值，见模块 docstring 的标定表。
DEFAULT_MIN_COVER = 0.10

#: **只留痕**模式开关（P-6 阶段一，默认关）。
#:
#: 为什么需要它（2026-12-13 实施时发现的方向不一致）：
#: `CIVIL_QA_SUPPORT_GATE` 一开就是**门控**——`verdict.py` 直接把 `status` 置 `retry`
#: 并打回，代码里**不存在** observe-only 通道，观测层也没有 support 的留痕入口
#: （`grep support app/observe/ app/loop/trace.py` = 0）。但执行计划要求「先留痕、
#: 标定误报率后再决定是否门控」，因为该判据的历史判别力是 **precision 0.80 /
#: recall 0.06**（`reports/支撑判据S1S2标定-2026-11-24.md:93-109`）：不冤枉人，
#: 但只覆盖 6% 的坏答案，且 T06/T34/T46/T47 类**一个都没抓到**。
#:
#: 两者同时给出时的优先级：**OBSERVE 优先**。只要 observe 开关为真，本模块一律
#: 不改变 status（哪怕 GATE 也开着）——留痕是门控的前置，语义上必须更保守。
OBSERVE_ENV = "CIVIL_QA_SUPPORT_OBSERVE"

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_CJK_ONLY = re.compile(r"[^\u4e00-\u9fff]")
#: 出现这些形态就说明答案「主张过」引用了，因此 claims 为空才值得警惕。
_REF_HINT_RE = re.compile(r"<ref\b|第\s*(?:[0-9]+|[一二三四五六七八九十百千零〇两]+)\s*条")

REASON_NO_CLAIM = "no_normative_claim"
REASON_LOW_COVERAGE = "low_coverage"


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    """开关是否打开。默认 False（未设真值即关）。"""
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def observe_only_on(env: Mapping[str, str] | None = None) -> bool:
    """只留痕模式是否打开。打开时本模块照常产出判定，但**不改变 status**。"""
    src = os.environ if env is None else env
    return str(src.get(OBSERVE_ENV, "")).strip().lower() in _TRUTHY


def enabled_any(env: Mapping[str, str] | None = None) -> bool:
    """是否应当执行判定（门控或留痕任一打开）。"""
    return switch_on(env) or observe_only_on(env)


def min_coverage(env: Mapping[str, str] | None = None) -> float:
    """覆盖率阈值。异常/越界输入退回 `DEFAULT_MIN_COVER`，不静默放行。"""
    src = os.environ if env is None else env
    raw = str(src.get(THRESHOLD_ENV, "")).strip()
    if raw:
        try:
            v = float(raw)
        except ValueError:
            v = 0.0
        if 0.0 < v <= 1.0:
            return v
    return DEFAULT_MIN_COVER


def _bigrams(text: str) -> set[str]:
    """中文二元组集合。只保留汉字，避免标点与引用标签污染覆盖率。"""
    t = _CJK_ONLY.sub("", text or "")
    return {t[i : i + 2] for i in range(len(t) - 1)}


def _text_of(art) -> str:
    """从 Article / dict / 任意带 `text` 属性的对象里取正文，取不到返回空串。"""
    if art is None:
        return ""
    text = getattr(art, "text", None)
    if text is None and isinstance(art, Mapping):
        text = art.get("text", "")
    return str(text or "")


@dataclass
class SupportFinding:
    """一条「未被支撑」的判定。只描述可核对的事实，不含法律评价。"""

    claim: str
    coverage: float
    citations: tuple[str, ...] = ()
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "claim": self.claim,
            "coverage": self.coverage,
            "citations": list(self.citations),
            "reason": self.reason,
        }


@dataclass
class SupportReport:
    enabled: bool = False
    #: 是否允许据此**打回**（门控）。留痕模式下为 False，判定结果仍写进 findings。
    enforce: bool = False
    threshold: float = DEFAULT_MIN_COVER
    claims_total: int = 0
    claims_with_citation: int = 0
    empty_claims: bool = False
    findings: list[SupportFinding] = field(default_factory=list)

    @property
    def flagged(self) -> bool:
        """是否应当介入。开关关时恒为 False——关闭态行为逐位不变。"""
        # 留痕模式（enabled=True / enforce=False）下 `flagged` 仍为 False，
        # 保证任何既有调用方拿到 False、不会误打回。
        return bool(self.enforce and self.findings)

    @property
    def observed(self) -> bool:
        """是否发现了问题（含留痕模式）——供 checks 诊断项使用。"""
        return bool(self.enabled and self.findings)

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "enforce": self.enforce,
            "threshold": self.threshold,
            "claims_total": self.claims_total,
            "claims_with_citation": self.claims_with_citation,
            "empty_claims": self.empty_claims,
            "flagged": self.flagged,
            "findings": [f.to_dict() for f in self.findings],
        }


def evaluate_support(answer: str, lookup, threshold: float | None = None) -> SupportReport:
    """评估答案的每条论断是否被其引用条文的正文支撑。

    参数
    ----
    answer : 待检答案（可含 `<ref id="…"/>` 与「《X》第 N 条」两种写法）。
    lookup : `article_id -> Article | dict | None`，可用 `Retriever.get` 直接传。
    threshold : 覆盖率阈值；缺省取 `min_coverage()`。

    返回
    ----
    `SupportReport`。开关关闭时 `enabled=False`、`findings` 为空，调用方可据此
    完全跳过——这是「默认关、行为逐位不变」的实现方式。
    """
    # P-6 阶段一：`observe_only_on()` 也要求执行判定（只是不改 status）。
    # 两者都关时 `on` 为 False，与改动前逐位相同。
    on = enabled_any()
    th = min_coverage() if threshold is None else float(threshold)
    claims = [c for c in split_claims(answer or "") if c.kind != "disclaimer"]
    report = SupportReport(
        enabled=on,
        threshold=round(th, 4),
        claims_total=len(claims),
        claims_with_citation=sum(1 for c in claims if c.citations),
    )
    # `enforce` 决定调用方是否允许据此打回；`enabled` 只表示「本次做过判定」。
    # 两者同开时 **observe 优先**：留痕是门控的前置，语义上必须取更保守的一侧，
    # 否则「打开 observe 去看误报率」这个动作本身就会开始打回，等于没做留痕。
    report.enforce = switch_on() and not observe_only_on()
    if not on:
        return report

    if not claims:
        # S2：主张过引用，却一条论断都抽不出来 = 空泛答案。
        if _REF_HINT_RE.search(answer or ""):
            report.empty_claims = True
            report.findings.append(
                SupportFinding(
                    claim=(answer or "").strip()[:160],
                    coverage=0.0,
                    reason=REASON_NO_CLAIM,
                )
            )
        return report

    for c in claims:
        if not c.citations:
            continue
        cb = _bigrams(c.text)
        if not cb:
            continue
        union: set[str] = set()
        for cid in c.citations:
            art = lookup(cid) if callable(lookup) else lookup.get(cid)
            union |= _bigrams(_text_of(art))
        if not union:
            # 引用 id 取不到正文：不当作「无支撑」（那是存在性核验的职责），只跳过。
            continue
        cov = len(cb & union) / len(cb)
        if cov < th:
            report.findings.append(
                SupportFinding(
                    claim=c.text[:160],
                    coverage=round(cov, 4),
                    citations=tuple(c.citations),
                    reason=REASON_LOW_COVERAGE,
                )
            )
    return report
