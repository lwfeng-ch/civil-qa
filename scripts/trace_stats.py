"""轨迹统计：按来源分开算通过率，并检查日志完整性。

为什么需要它
------------
`logs/traces.jsonl` 曾混进 CLI demo、单元测试、评测与真实问答四种来源。
统计「91.1% 通过率」时无法剔除重复的演示题——单题重复 648 次，占样本 38%。
这个数字写进论文会被直接质疑：样本不是独立运行。

本脚本做三件事：
1. **按来源分文件统计**，`traces.jsonl` 只算真实问答（chat/qa）；
2. **完整性自检**：损坏行数、缺 `source` 的历史行数、同一 session 的序列连续性；
3. **输出可直接引用的表格**，含每种来源的样本量与状态分布。

用法：
    python scripts/trace_stats.py
    python scripts/trace_stats.py --dir logs --json reports/trace_stats.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 真实运行的来源。演示与测试不能混进来算通过率。
REAL_SOURCES = {"chat", "qa"}
FINISH_EVENTS = {"final"}
# 轨迹里 status 有两种写法：验收判定用 "pass"，RunResult 用 "passed"。
# 统计时统一到 passed，否则通过率会恒为 0（真正踩过的坑）。
STATUS_ALIAS = {"pass": "passed", "giveup": "give_up"}
TERMINAL = {"passed", "give_up", "degraded", "blocked", "error"}


def _norm_status(raw: str) -> str:
    s = (raw or "").strip()
    return STATUS_ALIAS.get(s, s)


def scan(path: Path) -> dict:
    """逐行扫描一个轨迹文件，返回统计与完整性诊断。"""
    runs: dict[str, dict] = {}
    bad_lines: list[int] = []
    no_source = 0
    total_lines = 0
    seq_gaps: list[tuple[str, int, int]] = []

    with path.open(encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f, 1):
            total_lines += 1
            s = line.strip()
            if not s:
                continue
            try:
                rec = json.loads(s)
            except json.JSONDecodeError:
                # 损坏行是「一行一事件、可复算」这个前提失效的直接证据
                bad_lines.append(i)
                continue
            if "source" not in rec:
                no_source += 1
            sid = rec.get("session") or "?"
            ev = rec.get("event") or ""
            last_seq = runs.get(sid, {}).get("_last_seq", 0)
            seq = rec.get("seq")
            if isinstance(seq, int) and seq != last_seq + 1 and last_seq:
                seq_gaps.append((sid, last_seq, seq))

            r = runs.setdefault(
                sid, {"session": sid, "source": rec.get("source") or "?", "question": "", "_last_seq": 0}
            )
            if isinstance(seq, int) and seq > r["_last_seq"]:
                r["_last_seq"] = seq
            if ev == "start":
                r["question"] = rec.get("question") or ""
                r.setdefault("source", rec.get("source") or r["source"])
            elif ev in FINISH_EVENTS:
                r["status"] = _norm_status(rec.get("status") or "")
            elif ev == "blocked":
                r.setdefault("status", "blocked")
            elif ev == "gate_triggered":
                r.setdefault("gates", []).append(rec.get("gate") or rec.get("reason") or "?")

    # 没有 final 的运行视为未收尾（进程中断/崩溃），单列出来而不是算成失败
    for r in runs.values():
        r.pop("_last_seq", None)
        r.setdefault("status", "unfinished")

    return {
        "path": str(path),
        "total_lines": total_lines,
        "runs": list(runs.values()),
        "bad_lines": bad_lines,
        "no_source_lines": no_source,
        "seq_gaps": seq_gaps,
    }


def summarize(runs: list[dict]) -> dict:
    n = len(runs)
    if not n:
        return {"n": 0}
    status = Counter(r["status"] for r in runs)
    gates = Counter(g for r in runs for g in (r.get("gates") or []))
    finished = sum(v for k, v in status.items() if k in TERMINAL and k != "blocked")
    return {
        "n": n,
        "status": dict(status),
        # 通过率的分母只取「跑完并给出结论」的运行：
        # 把 blocked（超范围拦截）算进分母会稀释通过率，算进分子又会虚高。
        "completion_rate": round(status.get("passed", 0) / finished, 4) if finished else None,
        "blocked_rate": round(status.get("blocked", 0) / n, 4),
        "gate_rate": round(sum(gates.values()) / n, 4),
        "gates": dict(gates),
        "unfinished": status.get("unfinished", 0),
        "distinct_questions": len({r["question"] for r in runs if r["question"]}),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="轨迹统计（按来源分开，含完整性自检）")
    ap.add_argument("--dir", default="logs")
    ap.add_argument("--json", default="")
    args = ap.parse_args(argv)

    d = Path(args.dir)
    files = sorted(d.glob("traces*.jsonl"))
    if not files:
        print(f"[x] {d} 下没有 traces*.jsonl")
        return 2

    report: dict = {"files": {}, "integrity": {}}
    print("=" * 74)
    print(f"{'文件':<28}{'行数':<10}{'运行数':<10}{'损坏行':<8}{'无 source':<10}")
    print("-" * 74)

    all_real: list[dict] = []
    for f in files:
        s = scan(f)
        by_source: dict[str, list[dict]] = defaultdict(list)
        for r in s["runs"]:
            by_source[r["source"]].append(r)
        # 文件里若混有多种来源（历史数据），按行内 source 再分一次
        real = [r for r in s["runs"] if r["source"] in REAL_SOURCES]
        all_real.extend(real)

        report["files"][f.name] = {
            "total_lines": s["total_lines"],
            "runs": len(s["runs"]),
            "bad_lines": s["bad_lines"][:20],
            "bad_line_count": len(s["bad_lines"]),
            "no_source_lines": s["no_source_lines"],
            "by_source": {k: summarize(v) for k, v in by_source.items()},
            "real": summarize(real),
        }
        print(
            f"{f.name:<28}{s['total_lines']:<10}{len(s['runs']):<10}"
            f"{len(s['bad_lines']):<8}{s['no_source_lines']:<10}"
        )
        if s["seq_gaps"]:
            print(f"      [!] 序列不连续 {len(s['seq_gaps'])} 处（并发写未加锁的痕迹）：{s['seq_gaps'][:3]}")

    print("=" * 74)
    print("\n【真实运行（chat/qa）汇总】")
    real = summarize(all_real)
    print(json.dumps(real, ensure_ascii=False, indent=2))

    bad_total = sum(v["bad_line_count"] for v in report["files"].values())
    print("\n【完整性】")
    print(f"  损坏行总数        {bad_total}")
    print(f"  无 source 的历史行 {sum(v['no_source_lines'] for v in report['files'].values())}")
    if bad_total:
        print("  → 损坏行说明写入未加锁，相关统计不能作为证据引用")

    if args.json:
        p = Path(args.json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[i] 明细：{p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
