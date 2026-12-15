# -*- coding: utf-8 -*-
"""P-1 阶段一：池内高排名条文「已召回却未引用」的留痕判据（默认关）。

为什么需要它
------------
20 题诊断（`reports/diag20/`，2026-12-13）测出**召回 42/46 = 91.3%，但端到端引用
只有 26/46 = 56.5%**，两者之间的 16 个 gold 属于「已召回却未被引用」（B 类）。
现有代码里**没有任何通路**能发现这种形态：

- `app/loop/discipline.py::question_coverage` 只覆盖**题面要点**，入参是
  `(frame, answer, threshold)`，不接触证据池、citations 或检索排名；
- `repair.CHECK_TO_DEFECT` 的缺陷分类里没有「池内未引用」这一项；
- 唯一会「列出池里可引条文」的 `observation.no_citation_rescue_message` **只在零引用
  时触发**，对「引了几条、但漏了关键条」的形态完全无效。

本模块补的正是这一项缺口，但**只做留痕、不做门控**。

为什么只留痕（不是保守，是有实测依据）
------------------------------------
用 diag20 的 20 题离线上限扫描：把「本轮回填前列且未被引用」当作该提示的目标，
以 gold 为参照，朴素判据的可分辨性只有 **precision 0.13–0.29**——

    final_top3 未引用    标记 28 条 / 涉及 16 题，其中 gold 仅 6 条（0.21）
    final_top6 未引用    标记 70 条 / 涉及 19 题，其中 gold 仅 9 条（0.13）
    top3 且引用数≤1      标记 4 条  / 涉及 2 题， gold 2 条（0.50，但只覆盖 2 题）

即：直接门控会把 **79%–87%** 的提示打在非 gold 条文上。而 `verify.max_refs = 6` 是硬
上限，再加提示只会把答案推向 over-cite（diag20 上 over-cite（单题引用 >3）已占 4/20 题）。
故本模块产出的 `coverage:gap:*` **只写 checks 与 trace，绝不改 status、不改 answer、
不触发 retry**——先拿到真实假阳性率，再决定是否允许门控。

判据（全部确定性，不读 gold、不读题集）
------------------------------------
判据**不得使用 gold_articles**：引擎侧没有、也不应有题集数据（`Engine.run()` 只收
`question` 与 `history`）。这里的「高排名」= 本轮回填顺序的前 `rank_horizon` 条，
「未引用」= 不在 `citations` 里。

三条纪律
--------
1. **默认关**：`CIVIL_QA_COVERAGE_GAP` 未设真值时恒返回空列表；
2. **只诊断**：`gap_checks()` 只产出字符串，调用方只 append 进 `checks`；
3. **不参与验收**：`refs:N` / 门控数 / status 全不触碰（守卫见
   `tests/test_coverage_gap.py::test_checks_only_never_changes_status`）。
"""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence

SWITCH_ENV = "CIVIL_QA_COVERAGE_GAP"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: 只看回填顺序（≈池内高排名）的前 N 条。取 6：与 `verify.max_refs` 同量级——
#: 模型最多引 6 条，前 6 条之外的条文即便未引，也已被引用预算挤掉，不算「该引未引」。
RANK_HORIZON = 6

#: 附加到 checks 的诊断前缀。写成 `coverage:gap:` 而不是 `coverage_gap:`，
#: 是为了与 `structure:` / `support:` / `numeric_shadow:` 的诊断命名族保持一致。
CHECK_PREFIX = "coverage:gap:"


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    """开关是否打开。默认关，只认显式真值字符串。"""
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def rank_horizon_from_env(env: Mapping[str, str] | None = None) -> int:
    """`RANK_HORIZON` 的 env 覆盖。非法/非正数一律退回默认，不做静默放宽。"""
    src = os.environ if env is None else env
    raw = str(src.get("CIVIL_QA_COVERAGE_GAP_HORIZON", "")).strip()
    if not raw:
        return RANK_HORIZON
    try:
        v = int(raw)
    except ValueError:
        return RANK_HORIZON
    return v if v > 0 else RANK_HORIZON


def find_gaps(
    ranked_ids: Sequence[str],
    citations: Sequence[str],
    *,
    horizon: int = RANK_HORIZON,
) -> list[str]:
    """返回「池内前 `horizon` 名、但未被引用」的条文 id（保持池内顺序）。

    `ranked_ids` 必须是**本轮回填顺序**（不是 evidence.score 顺序）——
    取证已证两者的名次会错位（`app/loop/observation.py:34-39`）。

    纯函数，不读 env、不碰状态，便于单测直接钉住语义。
    """
    if not ranked_ids:
        return []
    cited = {str(c) for c in (citations or ())}
    out: list[str] = []
    for aid in list(ranked_ids)[: max(0, horizon)]:
        sid = str(aid)
        if sid and sid not in cited and sid not in out:
            out.append(sid)
    return out


def gap_checks(
    ranked_ids: Sequence[str],
    citations: Sequence[str],
    *,
    horizon: int | None = None,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """开关打开时返回 `coverage:gap:<id>` 形式的诊断项，关闭时恒返回空列表。"""
    if not switch_on(env):
        return []
    h = rank_horizon_from_env(env) if horizon is None else horizon
    return [CHECK_PREFIX + aid for aid in find_gaps(ranked_ids, citations, horizon=h)]


def gap_detail(
    ranked_ids: Sequence[str],
    citations: Sequence[str],
    *,
    horizon: int | None = None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """trace 用的结构化留痕（含排名位次），开关关闭时返回空 dict。"""
    if not switch_on(env):
        return {}
    h = rank_horizon_from_env(env) if horizon is None else horizon
    gaps = find_gaps(ranked_ids, citations, horizon=h)
    pos = {str(aid): i + 1 for i, aid in enumerate(ranked_ids or ())}
    return {
        "horizon": h,
        "n_ranked": len(ranked_ids or ()),
        "n_cited": len({str(c) for c in (citations or ())}),
        "gaps": [{"id": g, "rank": pos.get(g)} for g in gaps],
    }
