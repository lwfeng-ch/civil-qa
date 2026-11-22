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

sys.path.insert(0, str(ROOT))
from scripts.trace_stats import _norm_status, main, scan, summarize  # noqa: E402


def _write(path: Path, records: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
    return path


def _run(sid, seq, event, **kw):
    return {"session": sid, "seq": seq, "event": event, "source": "qa", **kw}


def test_status_alias_and_completion_denominator(tmp_path):
    """别名要归一（否则通过率恒为 0）；blocked 与未收尾都不进完成率分母。"""
    assert _norm_status("pass") == "passed"
    assert _norm_status("passed") == "passed"
    assert _norm_status("giveup") == "give_up"

    p = _write(
        tmp_path / "traces.jsonl",
        [
            _run("a", 1, "start", question="q1"),
            _run("a", 2, "final", status="pass"),
            _run("b", 1, "start", question="q2"),
            _run("b", 2, "final", status="degraded"),
            _run("c", 1, "start", question="q3"),
            _run("c", 2, "blocked", reason="刑事"),
            _run("d", 1, "start", question="q4"),  # 进程中断，没有 final
        ],
    )
    s = scan(p)
    assert len(s["runs"]) == 4
    summary = summarize(s["runs"])
    assert summary["status"]["blocked"] == 1 and summary["status"]["passed"] == 1
    assert summary["unfinished"] == 1
    # 分母只有 a(passed) 与 b(degraded)：blocked 是设计行为、d 未收尾，都不算失败
    assert summary["completion_rate"] == 0.5


def test_corrupt_line_is_counted_not_crashed(tmp_path):
    """损坏行必须被计数并指出行号——它是「一行一事件、可复算」前提失效的直接证据。"""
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
    assert len(s["runs"]) == 1 and summarize(s["runs"])["completion_rate"] == 1.0


def test_trace_dir_split_end_to_end(tmp_path):
    """端到端：脚本读目录并按文件名区分来源；空目录必须非零退出，不能静默通过。"""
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

    # 没有轨迹文件时必须是失败退出：否则「统计为空」会被当成绿灯
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["--dir", str(empty)]) == 2
