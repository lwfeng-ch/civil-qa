# -*- coding: utf-8 -*-
"""法域路由（M3a，默认关）：回填阶段的可见性过滤，不触碰检索排序。

背景（2026-11-24 人工质检 T34 类缺陷）：
- 答案结论方向对，但依据整段落在《著作权法》（录音制作者权），而 gold 要的是
  民法典 1023 条第 2 款声音权益。检索层会把邻域法条一起召回（多路召回的代价），
  模型看到什么引什么；
- 这是「候选可见性」问题，不是排序问题——**重排序已被实测否决**
  （spec 1.4.2 红线：任何候选重排序都不得进入本需求）。

路由规则（全部确定性，spec 5.3.1 规则 5 + design 决策 #3/#4）：
1. 争点法域判定：`QueryIntent.domains` 的 top_score / total ≥ 0.5 且唯一 → 可判定；
   占比 <0.5 或并列 → **不干预**（宁可不过滤，不误过滤——understanding 存量
   弱点：保险/著作权跑偏先例正是靠低置信保护兜底）；
2. 候选法域归一（law 字段）：
   - 民法典（各编视为同法域 civil_code）
   - 民法典司法解释（法名含「民法典」，依附对应编 → 同法域 civil_code；
     **不得当独立法域剔除**——SC 题的正确依据多为司法解释）
   - 其他单行法（保险法/著作权法/劳动合同法等）→ 独立法域标签
3. 过滤：候选法域与争点（民法典编）**明确跨部门** → 从回填清单剔除；
   kept 相对顺序与 candidates 完全一致（禁止重排）。

2026-12-13 升级：从「减法剔除」到「加法引导」（T34 真因）
--------------------------------------------------------
全量实验（`reports/最终实验总结-7.5-2026-11-25.md` §4.2）记录 T34 give_up：
只做剔除时，著作权法条文消失后**模型手里也没有 1023 条的正向指引**，于是零引用。
剔除只回答了「不要看什么」，没回答「该看什么」——这是本模块原先的设计缺口。

故打开 `CIVIL_QA_DOMAIN_ROUTE` 时同时做两件事：
1. **减法**：与争点法域明确跨部门的候选从回填清单剔除（原有行为，保序不变）；
2. **加法**：在同一争点法域（民法典某编）内做 BM25 复召回，把该编内与题面最相关的
   条文**追加**到回填清单（追加在 kept 之后，仍不改 kept 相对顺序 → 不构成重排）。
   复召回用「题面 + 主章名 + 该编命中词」三路拼查询：实测 T34 只用题面时 1023 进不了
   前 6（题面里全是「录音制品/著作权」），加上章名「肖 像 权」后 1023 排到第 2。

两条兜底（宁可不过滤，也不把上下文挖空）：
- 剔除后可用候选（含追加的编内条文）< `MIN_KEPT` 条 → **回退不过滤**，
  reason=`domain_sparse_fallback`。覆盖「判定明确但删多了」这一原实现未覆盖的情形；
- 编内复召回为空（无索引 / 该编无命中）→ 只做减法，行为退回升级前（保持可逆）。

注入的条文**必须同时进证据池**（engine 侧 add_many），否则模型引用了「看得见却不在池里」
的条文会被锚定层判成悬空引用并剥离——这等于用一次剔除换来一次打回，比不注入更差。

开关 `CIVIL_QA_DOMAIN_ROUTE`（默认关）：关闭时 Engine 不调用本模块，
回填候选集与 trace 逐位不变。

`CIVIL_QA_DOMAIN_ROUTE_INJECT=0`：只做减法、不做加法（用于与 7.5 那批
「减法剔除」历史结果做单变量对照，默认开 = 加法引导）。
"""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from ..retrieval.understanding import DOMAIN_RATIO_THRESHOLD as _RATIO_THRESHOLD
from ..retrieval.understanding import focus_domain as _focus_domain
from .evidence import Evidence

SWITCH_ENV = "CIVIL_QA_DOMAIN_ROUTE"
#: 只做减法、不做加法的开关（默认开 = 加法引导；置 0 复现升级前行为）。
INJECT_ENV = "CIVIL_QA_DOMAIN_ROUTE_INJECT"
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})

#: top_domain 得分占比阈值。**不在这里另立常量**：唯一事实源是
#: `retrieval.understanding.DOMAIN_RATIO_THRESHOLD`，这里只做 re-export，
#: 避免「改一处、漏一处」导致路由判定与前端口径静默漂移（2026-12-15）。
DOMAIN_RATIO_THRESHOLD = _RATIO_THRESHOLD

#: 编内复召回追加条数上限。
#:
#: 取 4：T34 实测该编内前 4 条即含两条 gold（1023 第 2、1019 第 4）；再多只是
#: 同章噪声（1021/1018/1020），既撑上下文又给「罗列式引用」提供诱因。
INJECT_LIMIT = 4

#: 剔除后可用候选下限：低于它就不值得过滤（宁可把跨部门候选还给模型）。
MIN_KEPT = 3

#: 民法典主体法名（law 字段完整名）。
_CIVIL_CODE_LAW = "中华人民共和国民法典"

#: 民法典司法解释的法名特征（依附对应编，归入 civil_code 法域）。
_INTERP_HINTS = ("最高人民法院",)


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def inject_on(env: Mapping[str, str] | None = None) -> bool:
    """加法引导是否启用。默认 True；显式置 0/false/off 才退回纯减法。"""
    src = os.environ if env is None else env
    return str(src.get(INJECT_ENV, "")).strip().lower() not in _FALSY


def _law_of(cand) -> str:
    """候选条文的法名（兼容 dict 形态与 Evidence 对象）。"""
    if isinstance(cand, Mapping):
        ev = cand.get("evidence")
        if ev is not None:
            return str(getattr(ev, "law", "") or "")
        return str(cand.get("law") or "")
    return str(getattr(cand, "law", "") or "")


def _id_of(cand) -> str:
    if isinstance(cand, Mapping):
        ev = cand.get("evidence")
        if ev is not None:
            return str(getattr(ev, "id", "") or "")
        return str(cand.get("id") or "")
    return str(getattr(cand, "id", "") or "")


def domain_label(law: str) -> str:
    """法名 → 法域标签：民法典各编与民法典司法解释 → civil_code；单行法 → 简名。"""
    law = (law or "").strip()
    if law == _CIVIL_CODE_LAW:
        return "civil_code"
    if law.startswith("最高人民法院") and "民法典" in law:
        return "civil_code"  # 民法典司法解释依附对应编，非跨部门
    if law.startswith("最高人民法院"):
        return "judicial_interp_other"
    return law or "unknown"


@dataclass(frozen=True)
class RoutingResult:
    """路由结果：kept 保序（与 candidates 相对顺序一致），filtered 留痕。

    `reason` 三态：
    - routed：争点法域可判定，执行了路由过滤（无论是否实际剔除条目）
    - domain_ambiguous：争点跨法域/无域名/候选为空 → 不干预（kept == candidates）
    - domain_confidence_low：top_domain 占比 <0.5 或并列最高 → 不干预
    - domain_sparse_fallback：判定明确但剔除后可用候选 < MIN_KEPT → 回退不过滤
    """

    kept: list = field(default_factory=list)
    filtered: list = field(default_factory=list)
    reason: Literal[
        "routed", "domain_ambiguous", "domain_confidence_low", "domain_sparse_fallback"
    ] = "domain_ambiguous"
    #: 本次追加的编内条文 id（加法引导留痕；纯减法时为 []）。
    injected: tuple[str, ...] = ()


def focus_part(intent) -> str | None:
    """争点法域可判定时返回对应民法典编名（= Article.part 字面值），否则 None。

    纯转发到 `understanding.focus_domain`：判据只有一份实现。改造前这里
    自带一份「占比 ≥0.5 且不并列」的逻辑，与 `hybrid._prior` 的「domains 非空
    即加权」不同口径，导致界面说「未识别案由」而检索实际已按编加权。
    """
    return _focus_domain(intent)


def recall_in_focus(
    retriever,
    intent,
    *,
    limit: int = INJECT_LIMIT,
) -> list[dict]:
    """在争点法域（民法典某编）内部做 BM25 复召回，返回可直接回填的候选。

    为什么限定在「编」而不是「章」：章信号来自 `understanding`，本身可能只命中
    场景词（T34 的章名「肖 像 权」正是靠「录音」命中）。编的范围更宽，错误章的
    代价只是多召回几条同编条文；限定到错章则会把正确条文整章挡在外面。
    章名只用于**拼查询**（提升同章条文的分值），不作过滤条件。

    纯读：不修改 retriever、不碰证据池；返回 `{"evidence","id","text"}` 形态，
    与 `engine._search` 的 results 同构，便于同一套渲染函数消费。
    """
    if not inject_on() or limit <= 0:
        return []
    part = focus_part(intent)
    if not part:
        return []
    articles = list(getattr(retriever, "articles", []) or [])
    bm25 = getattr(retriever, "bm25", None)
    if not articles or bm25 is None:
        return []
    question = str(getattr(intent, "question", "") or "").strip()
    if not question:
        return []
    allowed = {
        a.id
        for a in articles
        if (a.law_abbr or "").strip().strip("《》") == "民法典" and a.part == part
    }
    if not allowed:
        return []
    chapters = list(getattr(intent, "chapters", []) or [])
    query = question
    if chapters:
        # 章名里含全角空格（「肖　像　权」），按检索层的归一函数处理，避免
        # 因为空格形态不同把章名拼成三个无意义单字。
        from ..retrieval.hybrid import chapter_title

        query = f"{query} {chapter_title(chapters[0])}"
    terms = (getattr(intent, "matched_terms", {}) or {}).get(part) or []
    if terms:
        query = query + " " + " ".join(str(t) for t in terms)
    hits = bm25.search(query, top_k=limit, allowed=allowed)
    by_id = {a.id: a for a in articles}
    out: list[dict] = []
    for art_id, score in hits:
        art = by_id.get(art_id)
        if art is None:
            continue
        ev = Evidence.from_article(art, query, 0, score, "domain_route")
        out.append({"evidence": ev, "id": ev.id, "text": ev.text})
    return out


def route_observation(
    intent,
    candidates: Sequence,
    injected: Sequence = (),
    *,
    min_kept: int = 0,
) -> RoutingResult:
    """对回填候选做法域过滤（确定性纯函数，同输入恒同输出）。

    kept 的相对顺序与 candidates 完全一致（禁止重排，决策 #3）；
    被剔除条目进入 filtered（(id, 法域标签) 对），供 trace routing_events 留痕。

    `injected`：编内复召回结果（见 `recall_in_focus`）。它们**追加在 kept 之后**，
    因此不改变原有候选的相对顺序——这条纪律不因加法引导而放松（spec 1.4.2 红线）。
    追加条目只在法域一致时才会进入（复召回已按编过滤，这里再校验一次，
    防止调用方传错）。

    `min_kept`：剔除后可用候选（kept + injected）的下限；低于它则**回退不过滤**
    （reason=domain_sparse_fallback）。**默认 0 = 不启用兜底**，模块行为与升级前
    逐位相同；Engine 走真实链路时显式传 `MIN_KEPT`（3）。这样既有守卫用例的
    契约（小样本也要 routed）不被新兜底改写——旧断言的语义是「路由会剔跨部门」，
    而不是「样本只有 2 条时也剔」，二者必须分开表达。
    """
    if not candidates:
        # 候选为空本身没有「剔除」可言，但编内复召回仍可提供起点（T34 早期轮次
        # 就可能是这种形态：检索只召回了著作权法，剔除后为空）。
        extra = _dedup_injections(injected, set())
        return RoutingResult(kept=extra, filtered=[], reason="domain_ambiguous",
                             injected=tuple(_id_of(c) for c in extra))

    domains = list(getattr(intent, "domains", []) or [])
    if not domains:
        return RoutingResult(kept=list(candidates), filtered=[], reason="domain_ambiguous")

    top_name, top_score = domains[0]
    total = sum(s for _, s in domains) or 1.0
    ratio = top_score / total
    tied = len(domains) > 1 and domains[1][1] == top_score
    if ratio < DOMAIN_RATIO_THRESHOLD or tied:
        return RoutingResult(kept=list(candidates), filtered=[], reason="domain_confidence_low")

    # 争点法域可判定：QueryIntent.domains 全部为民法典编名（understanding 域表），
    # 争点法域即 civil_code；剔除明确跨部门的单行法候选。
    focus_label = "civil_code"
    kept: list = []
    filtered: list[tuple[str, str]] = []
    for cand in candidates:
        label = domain_label(_law_of(cand))
        if label == focus_label:
            kept.append(cand)
        else:
            filtered.append((_id_of(cand), label))
    kept_ids = {_id_of(c) for c in kept}
    extra = _dedup_injections(injected, kept_ids)
    if filtered and min_kept > 0 and len(kept) + len(extra) < min_kept:
        # 判定明确、**确实剔除了东西**，但可用候选太少：把跨部门候选还回去
        # （宁可不过滤）。`filtered` 非空这个前提不能省：候选本来就少于
        # `min_kept`、什么也没剔的场景下「回退」等于什么都没做，却会把
        # reason 从 routed 改写成 fallback，污染 trace 口径。
        # 复召回结果仍然保留——它的价值与「是否过滤」无关。
        return RoutingResult(
            kept=list(candidates) + extra,
            filtered=[],
            reason="domain_sparse_fallback",
            injected=tuple(_id_of(c) for c in extra),
        )
    return RoutingResult(
        kept=kept + extra,
        filtered=filtered,
        reason="routed",
        injected=tuple(_id_of(c) for c in extra),
    )


def _dedup_injections(injected: Sequence, existing: set[str]) -> list:
    """追加去重：跳过已在 kept 中的 id，并保持注入顺序（不重排）。"""
    out: list = []
    seen = set(existing)
    for cand in injected or ():
        cid = _id_of(cand)
        if not cid or cid in seen:
            continue
        if domain_label(_law_of(cand)) != "civil_code":
            continue
        seen.add(cid)
        out.append(cand)
    return out
