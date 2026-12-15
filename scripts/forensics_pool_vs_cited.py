# -*- coding: utf-8 -*-
"""取证：金标条文是「没检索到」还是「检索到了没引」。

纯离线脚本，不调模型、不烧额度。两种口径：

1. **严格（默认，--strict）**：只看**单个 session** 自己的 search hits 与 verify citations。
   这是真实发生的单次问答，不受「多次跑批取并集」的乐观偏差影响。
2. **宽松（--loose）**：同题所有 session 的 hits 取并集。**仅供对照，不可作结论**
   ——多次运行总有某次召回成功，会系统性高估「已进池」。

用法：
    python scripts/forensics_pool_vs_cited.py                 # 严格口径，末尾 100 个 session
    python scripts/forensics_pool_vs_cited.py --sessions 200
    python scripts/forensics_pool_vs_cited.py --loose

口径（必须与报告一起读）：
- 严格口径依赖 trace 里 `verify` 事件的 `citations`（只取 status=pass 的那次）。
- gold 用题集给的版本（v1.1 含司法解释）。**注意**：若 trace 里混有司法解释入库前的
  跑批，漏引会偏高；本脚本无法自动区分，故报告里必须写明取了多少 session。
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_trace(trace_path: Path) -> tuple[dict[str, str], dict[str, set[str]], dict[str, list[str]], list[str]]:
    """返回 (session->question, session->hits 并集, session->通过时的 citations, session 顺序)。"""
    sess_q: dict[str, str] = {}
    sess_hits: dict[str, set[str]] = defaultdict(set)
    sess_cit: dict[str, list[str]] = {}
    order: list[str] = []
    with trace_path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            ev, sid = e.get("event"), e.get("session")
            if ev == "start":
                sess_q[sid] = e.get("question") or ""
                order.append(sid)
            elif ev == "search":
                sess_hits[sid].update(e.get("hits") or [])
            elif ev == "verify" and e.get("status") == "pass":
                # 最后一次 pass 的引用即为最终引用
                sess_cit[sid] = list(e.get("citations") or [])
    return sess_q, sess_hits, sess_cit, order


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace", default="logs/eval/traces.eval.jsonl")
    ap.add_argument("--testset", default="data/eval/case_testset_v1.1.jsonl")
    ap.add_argument("--loose", action="store_true", help="宽松口径（多次跑批并集），仅对照用")
    ap.add_argument("--sessions", type=int, default=100, help="严格口径下取最后 N 个 session")
    args = ap.parse_args()

    trace_path = ROOT / args.trace
    testset_path = ROOT / args.testset
    for p in (trace_path, testset_path):
        if not p.exists():
            print(f"[x] 文件不存在：{p}")
            return 2

    sess_q, sess_hits, sess_cit, order = load_trace(trace_path)
    tests = [json.loads(l) for l in testset_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    by_q = {t.get("question"): t for t in tests}

    if args.loose:
        q_pool: dict[str, set[str]] = defaultdict(set)
        for sid, hits in sess_hits.items():
            q = sess_q.get(sid)
            if q:
                q_pool[q] |= hits
        stat = {"full&cited": 0, "full&notcited": 0, "partial": 0, "none": 0}
        for t in tests:
            gold = set(t.get("gold_articles") or [])
            if not gold:
                continue
            pool = q_pool.get(t.get("question") or "", set())
            if gold <= pool:
                stat["full&cited"] += 1  # 宽松口径下无法单题确定引用，只报池
            elif pool & gold:
                stat["partial"] += 1
            else:
                stat["none"] += 1
        print("[宽松口径] 注意：不同跑批混合，且无 citations 对照，仅供参照")
        print(json.dumps(stat, ensure_ascii=False, indent=2))
        return 0

    last = order[-args.sessions:]
    stat = {"full&cited": 0, "full&notcited": 0, "partial": 0, "none": 0}
    full_notcited: list[tuple[str, list[str], int, int]] = []

    for sid in last:
        t = by_q.get(sess_q.get(sid) or "")
        if not t:
            continue
        gold = set(t.get("gold_articles") or [])
        if not gold:
            continue
        pool = sess_hits.get(sid, set())
        cited = set(sess_cit.get(sid) or [])
        if gold <= pool:
            if gold <= cited:
                stat["full&cited"] += 1
            else:
                stat["full&notcited"] += 1
                full_notcited.append((t["id"], sorted(gold - cited), len(cited), len(gold)))
        elif pool & gold:
            stat["partial"] += 1
        else:
            stat["none"] += 1

        # 名次分布由 rank_probe() 单独计算，见下

    total = stat["full&cited"] + stat["full&notcited"] + stat["partial"] + stat["none"]
    print(f"口径：严格（单次 session），取最后 {args.sessions} 个 session；有 gold 的题 {total}")
    print(json.dumps(stat, ensure_ascii=False, indent=2))
    for k, v in stat.items():
        if total:
            print(f"  {k:14s} {v:4d}  {v / total:6.1%}")
    print("\n[池中齐全却未引全]")
    for tid, miss, nc, ng in full_notcited:
        print(f"  {tid}: 漏 {miss}（引用 {nc} 条 / gold {ng} 条）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
