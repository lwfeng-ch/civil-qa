# -*- coding: utf-8 -*-
"""引用选择：判据、开关与「为什么默认关闭」。

本模块是「引用选择策略」一线的判定实现，分两层：

1. `missing_gaps` —— **离线判据**，已对齐人工 11 例标签（TP=2 / FP=0 / FN=1 / TN=8）。
   它需要「论证维度」输入，而论证维度来自评测标注 `key_points`，**线上不存在**。
2. `runtime_gap_hints` —— **线上代理判据**，只用条文正文 / 答案正文 / 已引条文正文。
   实测（`reports/citation-online-proxy2-2026-11-14.json`）：在 80 道经批次认证的可答题上，
   最好一档标出 53 条、其中 gold 仅 4 条（命中率 7.5%）；放开限流则 1658 条里 35 条 gold（2.1%）。
   即每补 13–47 条只有 1 条是 gold，其余都会拉低 `citation_precision`。

结论（预注册硬闸：FP 不为 0 不上线）：**线上引用选择不上线**。

- 默认关闭：`CIVIL_QA_CITATION_SELECT` 未设真值时 `runtime_gap_hints` 恒返回空列表；
- `app/loop/engine.py` **未接线**，关掉开关与不接线时行为逐位等于改动前；
- 本模块当前只服务离线分析与论文口径，**不声称已上线**。

判据（四门全过才判「可修复」）：

  G1 维度存在   ``dim_sim >= dim_min``
  G2 维度未覆盖 ``dim_cov < kp_threshold``
  G3 主导性     ``dim_sim - best_cited_cov >= margin``
  G4 同制度替代 ``sub_text < sub_max``

覆盖率口径统一走 `app/judge.py::text_overlap`，不另立第二套近似匹配。
"""
from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from ..judge import text_overlap

# 显式开关。默认关闭：关闭时本模块不产生任何补引行为，也不影响验收判定。
SWITCH_ENV = "CIVIL_QA_CITATION_SELECT"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    """开关是否打开。默认关闭，且只认显式的真值字符串。"""
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


@dataclass(frozen=True)
class GateConfig:
    """离线判据参数。默认值 = 预注册定档值（`reports/引用选择-2026-11-14.md` §3）。"""

    dim_min: float = 0.30
    margin: float = 0.00
    sub_max: float = 0.40
    kp_threshold: float = 0.40
    # 0 = 不限（与 verify.max_refs 的 0 语义一致）
    max_added: int = 0


PRE_REGISTERED = GateConfig()


@dataclass(frozen=True)
class RuntimeConfig:
    """线上代理判据参数。**不推荐启用**——命中率 7.5%，见模块 docstring。"""

    cov_min: float = 0.40
    sub_max: float = 0.40
    rel_q_min: float = 0.05
    max_added: int = 1


RUNTIME_PROXY = RuntimeConfig()


@dataclass(frozen=True)
class Gap:
    """一条「维度已存在、答案既未引也未覆盖」的判定结果。"""

    candidate_id: str
    dim: str
    dim_sim: float
    dim_cov: float
    best_cited_cov: float
    sub_text: float

    @property
    def gain(self) -> float:
        """缺失条对该维度的贴合度，超出最佳已引条的部分。"""
        return self.dim_sim - self.best_cited_cov

    def as_dict(self) -> dict:
        return {
            "candidate_id": self.candidate_id,
            "dim": self.dim,
            "dim_sim": round(self.dim_sim, 3),
            "dim_cov": round(self.dim_cov, 3),
            "best_cited_cov": round(self.best_cited_cov, 3),
            "sub_text": round(self.sub_text, 3),
            "gain": round(self.gain, 3),
        }


def _dimension_for(text: str, dimensions: Sequence[str]) -> tuple[str, float]:
    """该条文最贴合的论证维度及其贴合度（无维度时返回空串与 0.0）。"""
    best, best_sim = "", 0.0
    for d in dimensions:
        sim = text_overlap(d, text)
        if sim > best_sim:
            best, best_sim = d, sim
    return best, best_sim


def _max_over(sources: Iterable[str], target: str) -> float:
    """`target` 在 sources 里的最大覆盖率（sources 为空 → 0.0）。"""
    best = 0.0
    for s in sources:
        cov = text_overlap(target, s)
        if cov > best:
            best = cov
    return best


def missing_gaps(
    dimensions: Sequence[str],
    answer: str,
    candidates: Sequence[tuple[str, str]],
    cited_ids: Iterable[str] = (),
    cited_texts: Sequence[str] = (),
    cfg: GateConfig = PRE_REGISTERED,
) -> list[Gap]:
    """离线判据：返回「该论证维度已存在、答案既未引也未覆盖」的候选。

    `dimensions` 就是 `key_points`（评测标注）。**线上没有这个输入**，
    所以本函数只用于离线度量、论文口径与回归测试，不是运行时路径。

    `candidates` 是 `(条文 id, 条文正文)` 序列；`cited_ids` 已引条文 id；
    `cited_texts` 已引条文正文（可为空，此时 G3/G4 退化为只看缺失条本身）。
    """
    cited = set(cited_ids)
    out: list[Gap] = []
    for cid, text in candidates:
        if cid in cited or not text:
            continue
        dim, dim_sim = _dimension_for(text, dimensions)
        if dim_sim < cfg.dim_min:  # G1 维度存在
            continue
        dim_cov = text_overlap(dim, answer)
        if dim_cov >= cfg.kp_threshold:  # G2 答案已覆盖该维度
            continue
        best_cited = _max_over(cited_texts, dim)
        if dim_sim - best_cited < cfg.margin:  # G3 已引条文更贴合该维度
            continue
        if _max_over(cited_texts, text) >= cfg.sub_max:  # G4 同制度内已有条文支撑
            continue
        out.append(
            Gap(
                candidate_id=cid,
                dim=dim,
                dim_sim=dim_sim,
                dim_cov=dim_cov,
                best_cited_cov=best_cited,
                sub_text=_max_over(cited_texts, text),
            )
        )
        if cfg.max_added and len(out) >= cfg.max_added:
            break
    return out


def runtime_gap_hints(
    question: str,
    answer: str,
    candidates: Sequence[tuple[str, str]],
    cited_ids: Iterable[str] = (),
    cited_texts: Sequence[str] = (),
    cfg: RuntimeConfig = RUNTIME_PROXY,
    enabled: bool | None = None,
) -> list[str]:
    """线上代理判据：返回「建议补引」的候选 id。**默认关闭且不推荐启用**。

    判据 = 答案未覆盖该条（`text_overlap(条文, 答案) < cov_min`）
          且 没有更直接的已引条（`sub_text < sub_max`）
          且 与题面有关联（`text_overlap(题面, 条文) >= rel_q_min`）。
    最后一条是实测必需的：去掉它，同一批数据标出 1628 条、其中 gold 仅 33 条（2.0%）。

    即便打开，本模块也**没有被 `engine.py` 调用**：实测非 gold 占比 92%–98%，
    启用会把答案变长而不是变专业，见模块 docstring 的负结论。
    """
    on = switch_on() if enabled is None else bool(enabled)
    if not on:
        return []
    cited = set(cited_ids)
    out: list[str] = []
    for cid, text in candidates:
        if cid in cited or not text:
            continue
        if text_overlap(text, answer) >= cfg.cov_min:
            continue
        if _max_over(cited_texts, text) >= cfg.sub_max:
            continue
        if text_overlap(question, text) < cfg.rel_q_min:
            continue
        out.append(cid)
        if cfg.max_added and len(out) >= cfg.max_added:
            break
    return out
