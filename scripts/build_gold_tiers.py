# -*- coding: utf-8 -*-
"""金标准分级标注辅助工具：导出双人分级底稿，回写 sidecar 分级文件。

为什么必须有工具而不是手工编辑
--------------------------------
分级文件 `data/eval/case_testset_v1.1.gold_tier.jsonl` 要过三重校验
（app/gold_tiers.py：并集==gold、交集为空、编号真实存在）。手工编辑
必然出错，且回写必须**幂等追加**（重复运行不产生重复行，旧行不动——
分级裁决记录是留痕证据，改历史等于改判定口径）。

双人分级流程（与 κ 盲标同构的纪律）：
1. `--export`：导出分级工作底稿（每题 id / gold 集合 / 争点摘要），
   **不含任何 judge 结果与系统判定信息**——分级员看这些会被带偏；
2. 两名分级员独立标 required（其余自动落 related）；
3. 意见分歧的题由 Lead 裁决，`adjudication` 字段留痕；
4. `--apply`：把标注结果回写 sidecar，回写前先跑三重校验（回写即合法）。

用法
----
    # 1) 导出底稿（csv 或 jsonl）
    python scripts/build_gold_tiers.py --export --draft reports/gold-tier-draft-2026-11-25.jsonl

    # 2) 底稿填好后回写 sidecar（先校验，合法才写）
    python scripts/build_gold_tiers.py --apply reports/gold-tier-draft-filled-2026-11-25.jsonl

    # 3) 查看分歧待裁定清单
    python scripts/build_gold_tiers.py --export --draft ... --show-conflicts
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.gold_tiers import (  # noqa: E402
    CORPUS_INDEX_PATH,
    GoldTierRecord,
    GoldTierValidationError,
    load_gold_tiers,
)

DEFAULT_TESTSET = "data/eval/case_testset_v1.1.jsonl"
DEFAULT_TIER = "data/eval/case_testset_v1.1.gold_tier.jsonl"


def _load_testset(path: Path) -> list[dict]:
    items = [
        json.loads(l)
        for l in path.read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]
    return items


def _corpus_ids() -> set[str] | None:
    p = ROOT / CORPUS_INDEX_PATH
    if not p.exists():
        return None
    ids: set[str] = set()
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ids.add(str(json.loads(line).get("id") or ""))
        except json.JSONDecodeError:
            continue
    return ids or None


def export_draft(testset: list[dict], out_path: Path, fmt: str = "jsonl") -> int:
    """导出分级工作底稿：每题 id、gold 集合、争点摘要（conclusion/key_points）。

    底稿**刻意不含 judge 结果**：分级是数据层动作，与判定链隔离。
    """
    rows = []
    for t in testset:
        gold = t.get("gold_articles") or []
        if not gold:
            continue
        rows.append({
            "id": t["id"],
            "gold_articles": gold,
            # 争点摘要：帮分级员判断「哪条是必要依据」，不是判定信息
            "conclusion": t.get("conclusion") or "",
            "key_points": t.get("key_points") or [],
            # 两名分级员各自填 required 子集（id 列表），其余自动落 related
            "required_a": [],
            "required_b": [],
            # 分歧裁决留痕（Lead 填写）
            "adjudication": None,
        })
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "csv":
        with out_path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["id", "gold_articles", "conclusion", "required_a", "required_b", "adjudication"])
            for r in rows:
                w.writerow([
                    r["id"],
                    "|".join(r["gold_articles"]),
                    (r["conclusion"] or "").replace("|", "／"),
                    "|".join(r["required_a"]),
                    "|".join(r["required_b"]),
                    r["adjudication"] or "",
                ])
    else:
        with out_path.open("w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"[i] 底稿已导出 {out_path}（{len(rows)} 题，含 gold）")
    return 0


def _parse_filled(obj: dict) -> GoldTierRecord:
    """把填好的底稿行转成 GoldTierRecord。

    required 的取法（保守，与双人盲标合并规则一致）：
    - 两名分级员一致 → 直接用；
    - 有分歧（required_a != required_b）→ 必须已填 `adjudication` 裁决，
      取裁决结果；未裁决抛错（待裁定清单可由此导出）。
    """
    gold = [str(g) for g in obj.get("gold_articles") or []]
    a = [str(x) for x in (obj.get("required_a") or [])]
    b = [str(x) for x in (obj.get("required_b") or [])]
    adjudication = obj.get("adjudication")
    if a == b:
        required = a
    else:
        if not adjudication:
            raise GoldTierValidationError(
                str(obj.get("id") or "?"),
                ["双人 required 分歧且未裁决（先填 adjudication 再回写）"],
            )
        required = a if "a" in str(adjudication).lower()[:3] else b
        # 裁决写法约定：裁决文本应说明采用哪套；默认按首字符 A/B 选择
        head = str(adjudication).strip()[:1].upper()
        required = a if head == "A" else b
    required_set = set(required)
    related = [g for g in gold if g not in required_set]
    return GoldTierRecord(
        id=str(obj.get("id") or ""),
        gold_required=tuple(required),
        gold_related=tuple(related),
        adjudication=str(adjudication) if adjudication else None,
    )


def apply_filled(
    filled_path: Path,
    testset: list[dict],
    tier_path: Path,
    corpus_ids: set[str] | None,
) -> int:
    """把填好的底稿回写 sidecar。幂等追加：已存在的题跳过（旧行不动）。

    回写前先对**合并后的全量**跑三重校验——保证「回写即合法」，
    半截不合法状态永远不会落盘。
    """
    if not filled_path.exists():
        print(f"[x] 底稿不存在：{filled_path}")
        return 2

    existing: dict[str, GoldTierRecord] = {}
    if tier_path.exists():
        existing = load_gold_tiers(tier_path, testset, corpus_ids=corpus_ids)

    new_records: list[GoldTierRecord] = []
    conflicts: list[str] = []
    for line in filled_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        tid = str(obj.get("id") or "")
        if tid in existing:
            conflicts.append(tid)  # 已有分级不覆盖（幂等）
            continue
        new_records.append(_parse_filled(obj))

    # 全量合并后校验：临时文件级校验，合法才写正式 sidecar
    tmp_path = tier_path.with_suffix(".jsonl.tmp")
    all_rows = list(existing.values()) + new_records
    with tmp_path.open("w", encoding="utf-8") as f:
        for rec in all_rows:
            f.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")
    try:
        load_gold_tiers(tmp_path, testset, corpus_ids=corpus_ids)
    except GoldTierValidationError as exc:
        tmp_path.unlink(missing_ok=True)
        print(f"[x] 校验失败，未写入正式文件：{exc}")
        return 2
    tmp_path.replace(tier_path)

    print(f"[i] 回写完成：新增 {len(new_records)} 题，已存在跳过 {len(conflicts)} 题 → {tier_path}")
    if conflicts:
        print(f"[i] 跳过题号（sidecar 已有，不覆盖）：{conflicts}")
    return 0


def show_conflicts(tier_path: Path, testset: list[dict]) -> int:
    """导出分歧待裁定清单（adjudication 为空或双人 required 不一致的题）。"""
    if not tier_path.exists():
        print(f"[x] sidecar 不存在：{tier_path}")
        return 2
    records = load_gold_tiers(tier_path, testset, corpus_ids=_corpus_ids())
    pending = [
        r for r in records.values()
        if r.adjudication is None and (r.gold_required or r.gold_related)
        and len(r.gold_required) + len(r.gold_related) > 0
    ]
    # 底稿中 required_a != required_b 且 adjudication 为空的题才是待裁定
    print(f"[i] 已分级 {len(records)} 题；无裁决留痕 {len(pending)} 题（列表仅提示，待裁定以底稿为准）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testset", default=DEFAULT_TESTSET)
    ap.add_argument("--tier", default=DEFAULT_TIER)
    ap.add_argument("--export", action="store_true", help="导出分级底稿")
    ap.add_argument("--apply", default="", help="回填底稿路径（jsonl）")
    ap.add_argument("--draft", default="reports/gold-tier-draft.jsonl")
    ap.add_argument("--fmt", choices=("jsonl", "csv"), default="jsonl")
    ap.add_argument("--show-conflicts", action="store_true")
    args = ap.parse_args()

    testset_path = ROOT / args.testset
    if not testset_path.exists():
        print(f"[x] 题集不存在：{testset_path}")
        return 2
    testset = _load_testset(testset_path)
    tier_path = ROOT / args.tier
    ids = _corpus_ids()

    if args.export:
        return export_draft(testset, ROOT / args.draft, fmt=args.fmt)
    if args.apply:
        return apply_filled(Path(args.apply), testset, tier_path, ids)
    if args.show_conflicts:
        return show_conflicts(tier_path, testset)
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())