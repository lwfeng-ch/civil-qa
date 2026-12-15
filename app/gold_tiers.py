# -*- coding: utf-8 -*-
"""金标准口径分级（M2）：把 gold_articles 拆成「必需 / 相关」两级，度量完整度。

为什么要分级
------------
既有 `gold_cover_rate` 把 gold 集合里**每一条**都当必需：一条没引全就算不覆盖。
实测（2026-11-24 v1.1 口径）gold 集合扩大后 cover 掉到 0.167——其中相当一部分
「未引全」是**相关条文**（背景/补充依据）没引，而非答案缺了必要支撑。
不分级会导致：
1. 完整度指标系统性低估，修复方向被带偏（去堆引用数，撞 max_refs=6 上限）；
2. 无法区分「答案缺关键依据」与「答案少引了一条锦上添花的条文」——
   前者是真缺陷，后者是合法精炼。

纪律（全模块强制）
------------------
- **主题集零字节改动**：分级数据落在 sidecar 文件
  `data/eval/case_testset_v1.1.gold_tier.jsonl`，题集 v1/v1.1 文件一字节不动
  （历史跑批的 md5 校验依赖这一点）。
- **三重校验，违反即整批拒绝**：①required ∪ related == gold_articles；
  ②required ∩ related == ∅；③编号真实存在于语料。任何一条失败抛
  `GoldTierValidationError`（含题号与违反项），**禁止部分降级**——分级数据
  半对半错比没有更危险，它会让新口径看起来可信。
- **复用既有判定，不另写第二套**：`gold_cover_required_rate` 的覆盖判定与
  `scripts/run_eval.py::_add_quality_tiers` 的 `_hit` 同一集合语义
  （citations ∩ gold == 全部 gold），只是参照集合换成 required 子集。
  两套判定逻辑必然漂移，这是项目已两次吃过亏的「第二套口径」问题。
- **口径隔离**：v1 / v1.1 只允许并列分列；任何聚合字段引用双口径来源
  即抛 `CaliberViolationError`（`assert_single_caliber` 机械拦截）。
"""
from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

#: 默认 sidecar 路径（相对项目根）。标注由 scripts/build_gold_tiers.py 辅助产出。
DEFAULT_TIER_PATH = "data/eval/case_testset_v1.1.gold_tier.jsonl"

#: 语料编号集来源（相对项目根）。用于三重校验的第 ③ 层。
CORPUS_INDEX_PATH = "data/index/articles.jsonl"

#: 题集版本口径。两套口径的数字**禁止进入同一聚合**。
CaliberMode = Literal["v1", "v1.1"]


class GoldTierValidationError(Exception):
    """分级数据校验失败。消息含题号与违反项，整批拒绝加载（不部分降级）。"""

    def __init__(self, item_id: str, violations: Sequence[str]):
        self.item_id = item_id
        self.violations = list(violations)
        super().__init__(
            f"gold_tier 校验失败 [{item_id}]: " + "; ".join(self.violations)
        )


class CaliberViolationError(Exception):
    """口径混算被机械拦截：聚合字段引用了双口径（v1 与 v1.1）来源。"""


@dataclass(frozen=True)
class GoldTierRecord:
    """单题的分级结果。

    `gold_required`：答案**必须**依据的条文（缺一条即完整性缺陷）。
    `gold_related`：相关但非必需的条文（背景/补充依据，不引不算缺陷）。
    `adjudication`：双人分级意见分歧时 Lead 的裁决记录（无分歧为 None）。
    """

    id: str
    gold_required: tuple[str, ...] = ()
    gold_related: tuple[str, ...] = ()
    adjudication: str | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "gold_required": list(self.gold_required),
            "gold_related": list(self.gold_related),
            "adjudication": self.adjudication,
        }


def _load_corpus_ids(corpus_ids: Collection[str] | None) -> frozenset[str] | None:
    """语料编号集：显式传入优先；否则读默认索引文件；都不可用时返回 None。

    返回 None 表示「第 ③ 层校验无法执行」——此时由调用方决定是否放行
    （`load_gold_tiers` 的 strict 语义：文件存在但读不到，抛错）。
    """
    if corpus_ids is not None:
        return frozenset(corpus_ids)
    path = Path(__file__).resolve().parent.parent / CORPUS_INDEX_PATH
    if not path.exists():
        return None
    ids: set[str] = set()
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                ids.add(str(json.loads(line).get("id") or ""))
            except json.JSONDecodeError:
                continue
    return frozenset(ids) if ids else None


def load_gold_tiers(
    tier_path: str | Path,
    testset_items: Sequence[dict],
    *,
    corpus_ids: Collection[str] | None = None,
) -> dict[str, GoldTierRecord]:
    """加载 sidecar 分级文件并做三重校验。

    校验（任一失败抛 `GoldTierValidationError`，整批拒绝，禁止部分降级）：
    ① 每题 `required ∪ related == gold_articles`（分级不得增删 gold 集合）；
    ② 每题 `required ∩ related == ∅`（同一条文不得同时是必需与相关）；
    ③ 每个编号真实存在于语料（防手滑写错条号静默入表）。

    `testset_items` 为题集条目（含 `id` 与 `gold_articles`）；sidecar 只需覆盖
    被分级的题（允许子集——分级是渐进的），但**每个出现的条目必须通过三重校验**。
    语料编号集：`corpus_ids` 显式传入优先，否则读 `data/index/articles.jsonl`；
    两者都不可用时第 ③ 层跳过（离线测试场景），①② 仍强制。
    """
    path = Path(tier_path)
    if not path.exists():
        raise FileNotFoundError(f"gold_tier 文件不存在：{path}")

    gold_by_id: dict[str, set[str]] = {}
    for it in testset_items:
        tid = str(it.get("id") or "")
        if tid:
            gold_by_id[tid] = {str(g) for g in (it.get("gold_articles") or [])}

    known_ids = _load_corpus_ids(corpus_ids)

    records: dict[str, GoldTierRecord] = {}
    with path.open(encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise GoldTierValidationError(
                    f"<line {line_no}>", [f"JSON 解析失败: {exc}"]
                ) from exc
            tid = str(obj.get("id") or "")
            if not tid:
                raise GoldTierValidationError(
                    f"<line {line_no}>", ["缺 id 字段"]
                )
            required = tuple(str(x) for x in (obj.get("gold_required") or []))
            related = tuple(str(x) for x in (obj.get("gold_related") or []))
            adjudication = obj.get("adjudication")
            if adjudication is not None:
                adjudication = str(adjudication)

            violations: list[str] = []
            gold_set = gold_by_id.get(tid)
            if gold_set is None:
                violations.append("题号不在题集中")
            else:
                union = set(required) | set(related)
                if union != gold_set:
                    missing = gold_set - union
                    extra = union - gold_set
                    parts = ["required ∪ related != gold_articles"]
                    if missing:
                        parts.append(f"缺: {sorted(missing)}")
                    if extra:
                        parts.append(f"多: {sorted(extra)}")
                    violations.append("; ".join(parts))
                if set(required) & set(related):
                    violations.append(
                        f"required ∩ related 非空: "
                        f"{sorted(set(required) & set(related))}"
                    )
            if known_ids is not None:
                all_ids = set(required) | set(related)
                unknown = all_ids - known_ids
                if unknown:
                    violations.append(f"编号不存在于语料: {sorted(unknown)}")
            if violations:
                raise GoldTierValidationError(tid, violations)

            if tid in records:
                raise GoldTierValidationError(tid, ["题号重复（sidecar 必须幂等）"])
            records[tid] = GoldTierRecord(
                id=tid,
                gold_required=required,
                gold_related=related,
                adjudication=adjudication,
            )
    return records


# ---------------------------------------------------------------- 新口径计算


@dataclass(frozen=True)
class GoldCoverRequiredStats:
    """`gold_cover_required_rate` 的产出。

    `rate`：passed 且 required 全部引全 / 全部题数（分母与既有 gold_cover 同为 n，
    两者可直接并列比较）。
    `per_case`：逐题 required 缺失清单（含 tier_missing 留痕，不静默剔除分母）。
    `caliber`：口径声明（题集版本 + 语料规模），论文引用必须随数字带出。
    """

    rate: float
    n_denominator: int
    per_case: list[dict] = field(default_factory=list)
    caliber: str = ""
    tier_missing_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "gold_cover_required_rate": self.rate,
            "gold_cover_required_n": self.n_denominator,
            "gold_cover_required_tier_missing_ids": list(self.tier_missing_ids),
            "gold_cover_required_per_case": list(self.per_case),
            "caliber": self.caliber,
        }


def gold_cover_required_rate(
    rows: Sequence[dict],
    tiers: Mapping[str, GoldTierRecord],
    *,
    testset_version: Literal["v1", "v1.1"],
    corpus_size: int | None = None,
) -> GoldCoverRequiredStats:
    """必需条文覆盖率（复用既有 gold_cover 判定，参照集合换成 required 子集）。

    判定与 `run_eval.py::_add_quality_tiers` 完全同构：
    `status == "passed" ∧ required ⊆ citations`（集合语义，第二套判定必然漂移）。
    rows 中存在 tiers 缺失题号时按「全 gold 即 required」**保守**处理并留痕
    （不静默剔分母——剔分母会让指标悄悄变好看，是项目反复警告的失效模式）。
    """
    n = len(rows)
    if n == 0:
        return GoldCoverRequiredStats(
            rate=0.0, n_denominator=0, caliber=f"{testset_version}"
        )

    per_case: list[dict] = []
    tier_missing: list[str] = []
    n_ok = 0
    for r in rows:
        tid = str(r.get("id") or "")
        gold = set(r.get("gold") or [])
        record = tiers.get(tid)
        if record is not None:
            required = set(record.gold_required)
        else:
            # 保守分支：无分级时按「全 gold 均必需」，退化为既有 gold_cover 口径
            required = gold
            tier_missing.append(tid)
        cited = set(r.get("citations") or [])
        is_passed = str(r.get("status") or "") == "passed"
        missing = sorted(required - cited) if required else []
        hit_all = bool(required) and not missing
        if is_passed and hit_all:
            n_ok += 1
        case = {
            "id": tid,
            "status": r.get("status"),
            "n_required": len(required),
            "missing_required": missing,
            "covered": bool(is_passed and hit_all),
        }
        if record is None:
            case["tier_missing"] = True
        per_case.append(case)

    caliber = testset_version
    if corpus_size is not None:
        caliber = f"{testset_version}/corpus={corpus_size}"
    return GoldCoverRequiredStats(
        rate=round(n_ok / n, 4),
        n_denominator=n,
        per_case=per_case,
        caliber=caliber,
        tier_missing_ids=tier_missing,
    )


# ---------------------------------------------------------------- 口径隔离


def assert_single_caliber(summary: Mapping[str, object]) -> None:
    """同一报告中 v1 / v1.1 数字只允许**并列分列**，任何混算聚合即抛异常。

    判定规则（保守取向，宁可误拦不放过）：
    - `metric_table`（若存在）中同名 metric 出现两种 caliber → 允许（并列分列）；
    - 但此时**任何**不带 caliber 后缀的同名顶层聚合字段（如 `gold_cover_rate`、
      `gold_cover_required_rate`）都视为混算来源 → 抛 `CaliberViolationError`；
    - 单口径报告不受影响。
    """
    table = summary.get("metric_table")
    if not isinstance(table, Sequence) or isinstance(table, (str, bytes)):
        return
    calibers_by_metric: dict[str, set[str]] = {}
    for row in table:
        if not isinstance(row, Mapping):
            continue
        metric = str(row.get("metric") or "")
        caliber = str(row.get("caliber") or "")
        if metric and caliber:
            calibers_by_metric.setdefault(metric, set()).add(caliber)

    mixed = {m for m, cs in calibers_by_metric.items() if len(cs) > 1}
    if not mixed:
        return
    # 存在并列双口径时，顶层聚合字段即为混算风险来源
    aggregate_keys = set(summary.keys())
    conflicts = sorted(mixed & aggregate_keys)
    if conflicts:
        raise CaliberViolationError(
            f"口径混算被拦截：metric_table 中 {sorted(mixed)} 存在双口径并列，"
            f"但顶层聚合字段 {conflicts} 未声明口径来源。"
            f"v1 / v1.1 只允许分列呈现，禁止均值/求和/差值等跨口径聚合。"
        )
