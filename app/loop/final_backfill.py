# -*- coding: utf-8 -*-
"""末轮收敛（M4，默认关 CIVIL_QA_FINAL_BACKFILL）：提交前补齐高排名缺失条文。

背景（spec 5.4 规则 2，检索层取证）：
- gold 高度富集在检索排名最前面（前 6 含 73.4%），但**可见性**受两层侵蚀：
  ① 总字符预算（observation_total_chars）会把排名靠后的高价值条文挤出本轮回填；
  ② 多轮检索逐轮刷新 evidence 块，早期轮的条文在 messages 裁剪后可能已不可见；
- 模型提交 submit_answer 时若上下文里缺一条「曾进入前 6」的条文，
  答案的完整性（gold_cover）就结构性缺一块——它看不到的东西引不了。

纪律（design 决策 M4）：
- **每题最多触发一次**（backfill_sent 单次标志保证有界）；
- 补齐块与 observation 块同构（`<evidence>` 结构），受同源字符预算约束；
- 补齐轮**不计额外 attempts**（模型重交同答案不受惩罚）；
- 集合为空时零开销直通（不产生任何消息）；
- token 增幅 ≤ +10% 红线由预注册 A/B 验证，超红线按止损线回退（保持默认关）。
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

SWITCH_ENV = "CIVIL_QA_FINAL_BACKFILL"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: messages 中 evidence 块的 id 抽取（与 observation 渲染同构的标记）。
_EVIDENCE_ID_RE = re.compile(r'<evidence id="([^"]+)">')

#: 补齐块的字符预算（与 observation 单条上限同源量级）。
DEFAULT_PER_ITEM_CAP = 1200


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def visible_evidence_ids(messages: list[dict]) -> set[str]:
    """从当前 messages 计算可见 `<evidence id>` 集合（含历史轮残块）。"""
    ids: set[str] = set()
    for m in messages or []:
        content = str((m or {}).get("content") or "")
        ids.update(_EVIDENCE_ID_RE.findall(content))
    return ids


@dataclass(frozen=True)
class BackfillDecision:
    """末轮收敛决策：缺失清单 + 补齐块（空清单时零开销直通）。"""

    missing_ids: tuple[str, ...]
    block: str | None  # None = 无需补齐（集合为空）

    @property
    def triggered(self) -> bool:
        return self.block is not None


def missing_high_ranked(
    pool,
    visible_ids: set[str],
    *,
    high_rank_ids: set[str] | None = None,
    rank_horizon: int = 6,
) -> list:
    """证据池中「累计检索排名进入前 `rank_horizon` 且不在可见集合」的条文。

    `high_rank_ids`：Engine 主循环维护的累计高排名 id 集（每轮检索
    results 前 6（首轮）/前 3（后续轮）的 id 并集）。为 None 时退化用
    证据池 score 排名前 `rank_horizon`（近似，仅测试与降级场景）。
    返回保持池内顺序（不重排——纪律与检索层一致）。
    """
    items = getattr(pool, "items", None) or {}
    if not items:
        return []
    if high_rank_ids is None:
        ranked = sorted(items.values(), key=lambda e: -getattr(e, "score", 0.0))
        high = {e.id for e in ranked[: max(0, rank_horizon)]}
    else:
        high = set(high_rank_ids)
    out = [e for eid, e in items.items() if eid in high and eid not in visible_ids]
    return out


def final_backfill_block(items: list, *, per_item_cap: int = DEFAULT_PER_ITEM_CAP) -> str | None:
    """渲染补齐消息（与 observation 块同构，受单条字符预算约束）。

    空列表返回 None（零开销直通——不产生任何消息）。
    """
    if not items:
        return None
    blocks: list[str] = []
    for e in items:
        text = e.text or ""
        if len(text) > per_item_cap:
            text = text[:per_item_cap] + "\n……（已截尾）"
        blocks.append(f'<evidence id="{e.id}">\n{text}\n</evidence>')
    head = (
        "［末轮补齐］以下条文在检索排名中曾进入前列，但当前上下文未见。\n"
        "请基于**完整证据**重新确认你的提交：若需引用它们，请在答案中补入对应 `<ref>`；"
        "若确认无需引用，可以原样重新提交同一答案。"
    )
    return head + "\n" + "\n".join(blocks)