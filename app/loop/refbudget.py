# -*- coding: utf-8 -*-
"""引用数量：把 `max_refs` 一个数字拆成 `max_core_refs` / `max_total_refs`，并在代码层执行。

为什么必须在代码层做（交接文档 §6.4）：`verify.max_refs = 6` 的**唯一硬执行点**是
`app/verify/verdict.py:222`（`len(report.ok) > max_refs` 即打回，写 `too_many_refs:N`）。
提示词里那句「一条答案最多引 6 条」写在 `protocol.py:207`，是**独立硬编码**，
不随配置变——只改提示词等于没改代码层约束。

执行位置的实测清单（2026-11-15 逐处复核行号，见 `reports/引用数量口径更正-2026-11-15.md`）。
**行号是本轮给 `verdict.py` 加 6 行注释之后的 `grep -n` 实测值**（该文件因此整体下移 +6，
旧文档里的 208/246 等数字在本次改动后一律失效，勿再引用）：

| # | 位置 | 语义 |
|---|---|---|
| 1 | app/config.py:181 / config.yaml:83 | 定义处（两处一致，实测均为 6） |
| 2 | app/verify/verdict.py:222 | 引用门控：`len(report.ok) > max_refs` → 打回 `too_many_refs:N` |
| 3 | app/verify/verdict.py:176 | 信息项 `refs:N` = `len(report.checks)`，**不是**门控量 |
| 4 | app/verify/verdict.py:260 | `max_citations=6` 截断最终 citations（另一条上限；2026-11-22 由 8 对齐为 6） |
| 5 | app/loop/citation.py:329 / :354 | 默认 `DEFAULT_MAX_REFS=6`；补引余量 `room = max_refs - 已引` |
| 6 | app/loop/pipeline.py:276 | 降级出口把引用上限当**展示条数**复用 |
| 7 | app/loop/protocol.py:207 | 提示词硬编码「最多引 6 条」（与配置不同源） |
| 8 | app/loop/engine.py:970-985 | 维度补引前先按 `max_refs` 判 `room`，避免制造一次打回 |
| 9 | app/loop/engine.py:222 + 607-612 | 预算读取；verify **之前**的确定性裁剪 |
| 10 | app/loop/engine.py:931 | `_observation` 取 12 条进上下文（上下文条文数，≠引用数） |
| 11 | scripts/run_eval.py:547 | 评测侧 `over_cite_rate_last_turn` 复用 `refs:N`（阈值硬编码 3，非 max_refs） |
| 12 | config.yaml:24 top_k=10 | 检索候选数（与引用数无关） |

本模块只负责 #2 之前的**确定性裁剪**（去重 + 删到上限），落在 `app/loop/` 内，
不碰 `app/verify/` 的判定语义。

默认**关闭**（`CIVIL_QA_REF_BUDGET`）。关闭时 `budget_from_env()` 返回 `None`，
引擎不调用本模块，答案字符串逐位不变（守卫见 `tests/test_loop_refs.py`）。

默认值来源需要更正（2026-11-15 复核）：此前此处写「`too_many_refs` 打回 32 次，
`refs:7` 18 次 / `refs:8` 9 次 / `refs:9` 4 次 / `refs:10` 1 次，即模型稳定收敛在 7 条」，
该结论**无原始证据支撑**，且口径混用：`refs:N` 是 `len(report.checks)`（信息项，含悬空
引用），不是超限打回分布；`reports/eval-*.json` 全量里 `too_many_refs` 命中 **0 次**。
故 `core=6` / `total=7` 只是**兼容性占位默认值**：本模块默认关，未设 env 时行为逐位
等于改动前；且 `total` 会被 `min(verify.max_refs)` 夹住，默认配置（`verify.max_refs=6`）
下 `total` 实际等于 6，**不存在「7 条预算」**。真实收益需预注册跑批验证，本轮**未跑**。
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

SWITCH_ENV = "CIVIL_QA_REF_BUDGET"
CORE_ENV = "CIVIL_QA_MAX_CORE_REFS"
TOTAL_ENV = "CIVIL_QA_MAX_TOTAL_REFS"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

DEFAULT_MAX_CORE_REFS = 6
DEFAULT_MAX_TOTAL_REFS = 7

#: 与 verdict 的引用计数同一形态（`<ref id="…"/>`），不另立第二套解析。
_REF_TAG = re.compile(r'<ref\s+id="([^"]+)"\s*/?>')


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def _int(raw: str | None, default: int) -> int:
    txt = str(raw or "").strip()
    if not txt:
        return default
    try:
        return max(0, int(txt))
    except ValueError:
        return default


@dataclass(frozen=True)
class CitationBudget:
    core: int = DEFAULT_MAX_CORE_REFS
    total: int = DEFAULT_MAX_TOTAL_REFS

    def clamp(self, verify_max_refs: int) -> "CitationBudget":
        """把 total 夹到 verify 的硬上限内，并保证 core ≤ total。

        不夹的话，本模块把答案裁到 7 条，verdict 仍按 6 条打回——白裁一次。
        """
        limit = max(0, int(verify_max_refs or 0))
        total = self.total
        if limit and (not total or total > limit):
            total = limit
        core = self.core
        if total and core > total:
            core = total
        return CitationBudget(core=core, total=total)

    def to_dict(self) -> dict:
        return {"max_core_refs": self.core, "max_total_refs": self.total}


def budget_from_env(
    verify_max_refs: int = 0,
    env: Mapping[str, str] | None = None,
) -> CitationBudget | None:
    """读开关与上限。关闭时返回 `None`（引擎据此完全不调用本模块）。"""
    src = os.environ if env is None else env
    if str(src.get(SWITCH_ENV, "")).strip().lower() not in _TRUTHY:
        return None
    core = _int(src.get(CORE_ENV), DEFAULT_MAX_CORE_REFS)
    total = _int(src.get(TOTAL_ENV), DEFAULT_MAX_TOTAL_REFS)
    return CitationBudget(core=core, total=total).clamp(verify_max_refs)


@dataclass(frozen=True)
class TrimResult:
    original: str
    answer: str
    before: int
    after: int
    dropped: tuple[str, ...] = ()
    deduped: int = 0

    @property
    def changed(self) -> bool:
        return self.answer != self.original

    def to_dict(self) -> dict:
        return {
            "before": self.before,
            "after": self.after,
            "deduped": self.deduped,
            "dropped": list(self.dropped),
            "changed": self.changed,
        }


def trim_answer(answer: str, budget: CitationBudget) -> TrimResult:
    """确定性裁剪：同一 id 只保留首次出现，不同 id 按首次出现顺序保留前 `total` 条。

    只删 `<ref …/>` 标签，**不动正文一个字**——与 verdict 的「删的是引用，不是论证内容」
    保持同一立场。`core` 的语义是「核心依据保留数」：实现上等价于「按首次出现顺序保留
    前 N 条」，故 `core ≤ total` 由 `clamp()` 保证。
    """
    text = answer or ""
    matches = list(_REF_TAG.finditer(text))
    distinct = {m.group(1) for m in matches}
    before = len(distinct)
    if not matches:
        return TrimResult(text, text, 0, 0)

    kept: list[str] = []
    seen: set[str] = set()
    drop_spans: list[tuple[int, int]] = []
    dropped: list[str] = []
    deduped = 0
    for m in matches:
        cid = m.group(1)
        if cid in seen:
            deduped += 1
            drop_spans.append((m.start(), m.end()))
            continue
        if budget.total and len(seen) >= budget.total:
            drop_spans.append((m.start(), m.end()))
            dropped.append(cid)
            continue
        seen.add(cid)
        kept.append(cid)

    if not drop_spans:
        return TrimResult(text, text, before, before, (), 0)

    parts: list[str] = []
    last = 0
    for s, e in drop_spans:
        parts.append(text[last:s])
        last = e
    parts.append(text[last:])
    trimmed = "".join(parts)
    return TrimResult(text, trimmed, before, len(kept), tuple(dropped), deduped)
