"""轨迹统计口径的契约。

这三条都对应「数字看起来正常但含义是错的」这类问题：
1. `pass` 与 `passed` 必须归一 —— 不归一则通过率恒为 0；
2. 未收尾的运行必须单列 —— 算成失败会冤枉崩溃前的正常运行，算成通过又会虚高；
3. blocked 不能混进完成率分母 —— 超范围拦截是设计行为，不是失败。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "trace_stats.py"

sys.path.insert(0, str(SCRIPT.parent.parent))
from scripts.trace_stats import _norm_status, scan, summarize  # noqa: E402


def _write(path: Path, records: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
    return path


def _run(sid, seq, event, **kw):
    return {"session": sid, "seq": seq, "event": event, "source": "qa", **kw}


def test_status_aliases_normalized():
    assert _norm_status("pass") == "passed"
    assert _norm_status("passed") == "passed"
    assert _norm_status("give_up") == "give_up"
    assert _norm_status("giveup") == "give_up"


def test_scan_counts_and_status(tmp_path):
    p = _write(
        tmp_path / "traces.jsonl",
        [
            _run("a", 1, "start", question="q1"),
            _run("a", 2, "final", status="pass"),
            _run("b", 1, "start", question="q2"),
            _run("b", 2, "final", status="degraded"),
            _run("c", 1, "start", question="q3"),
            _run("c", 2, "blocked", reason="刑事"),
        ],
    )
    s = scan(p)
    assert len(s["runs"]) == 3
    summary = summarize(s["runs"])
    # a 通过，b 降级 → 完成率 1/2（blocked 不进分母）
    assert summary["completion_rate"] == 0.5
    assert summary["status"]["blocked"] == 1


def test_unfinished_is_separate(tmp_path):
    """没有 final 的运行单列 unfinished，不计入完成率分母。"""
    p = _write(
        tmp_path / "traces.jsonl",
        [
            _run("a", 1, "start", question="q1"),
            _run("a", 2, "final", status="pass"),
            _run("b", 1, "start", question="q2"),  # 进程中断，没有 final
        ],
    )
    s = scan(p)
    summary = summarize(s["runs"])
    assert summary["unfinished"] == 1
    assert summary["completion_rate"] == 1.0  # 只按真正收尾的那一条算


def test_corrupt_line_is_reported_not_crashed(tmp_path):
    """损坏行必须被计数而不是让统计崩掉；它也是「写入未加锁」的证据。"""
    p = tmp_path / "traces.jsonl"
    p.write_text(
        json.dumps(_run("a", 1, "start", question="q"), ensure_ascii=False)
        + "\n"
        + 'nswer", "valid": true\n'
        + json.dumps(_run("a", 2, "final", status="pass"), ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    s = scan(p)
    assert s["bad_lines"] == [2]


def test_trace_dir_split_end_to_end(tmp_path):
    """端到端：脚本能读目录并区分来源文件。"""
    _write(
        tmp_path / "traces.jsonl",
        [_run("a", 1, "start", question="q"), _run("a", 2, "final", status="pass")],
    )
    _write(
        tmp_path / "traces.demo.jsonl",
        [
            dict(_run("d", 1, "start", question="demo"), source="demo"),
            dict(_run("d", 2, "final", status="pass"), source="demo"),
        ],
    )
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--dir", str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "traces.demo.jsonl" in r.stdout
    # 真实运行汇总里只应有 1 次（demo 被排除）
    assert '"n": 1' in r.stdout
