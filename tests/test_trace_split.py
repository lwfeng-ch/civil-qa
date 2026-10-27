"""轨迹日志的写入契约。

两个性质，都对应真实事故：
1. **并发写入不能产生损坏行**。流式问答用自建线程跑 Engine，多个 Tracer 会同时
   追加同一个文件。此前每次 `open("a")` 写一行，行内容较大时会被插进来——
   真实日志里已经留下过 1 行被截断的 JSON（第 13839 行）。
   损坏行会让「一行一事件、可复算」这个前提失效。
2. **来源必须可分文件**。demo 与单元测试曾与真实问答混在同一份 traces.jsonl，
   导致「通过率」被重复样本稀释（单题重复 648 次，占 38%）。
"""
from __future__ import annotations

import json
import threading

from app.loop.trace import Tracer, trace_path_for


def _read_all(path):
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))  # 任何损坏行都会在这里抛异常
    return rows


def test_concurrent_writes_are_not_corrupted(tmp_path):
    """多线程并发写同一文件，每行必须始终是完整 JSON。"""
    path = tmp_path / "traces.jsonl"
    big = "法" * 4000  # 单行足够大，未加锁时几乎必然被插入

    def worker(idx: int) -> None:
        t = Tracer(path, session_id=f"s{idx:03d}", source="qa")
        for i in range(25):
            t.event("search", round=idx, i=i, payload=big)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    rows = _read_all(path)  # 损坏即失败
    assert len(rows) == 8 * 25
    # 每个 session 的 seq 必须是 1..25，不重不漏
    by_session: dict[str, list[int]] = {}
    for r in rows:
        by_session.setdefault(r["session"], []).append(r["seq"])
    for sid, seqs in by_session.items():
        assert sorted(seqs) == list(range(1, 26)), f"{sid} 序列异常"


def test_source_is_recorded(tmp_path):
    t = Tracer(tmp_path / "t.jsonl", source="eval")
    t.event("start", question="q")
    rows = _read_all(tmp_path / "t.jsonl")
    assert rows[0]["source"] == "eval"


def test_unknown_source_falls_back(tmp_path):
    t = Tracer(tmp_path / "t.jsonl", source="something-weird")
    assert t.source == "other"


def test_trace_path_splits_by_source(tmp_path):
    # 真实运行沿用 traces.jsonl，保持历史路径不变
    assert trace_path_for(tmp_path, "qa").name == "traces.jsonl"
    assert trace_path_for(tmp_path, "chat").name == "traces.jsonl"
    # 非真实来源各自独立，避免污染统计
    assert trace_path_for(tmp_path, "demo").name == "traces.demo.jsonl"
    assert trace_path_for(tmp_path, "test").name == "traces.test.jsonl"
    assert trace_path_for(tmp_path, "eval").name == "traces.eval.jsonl"


def test_write_failure_does_not_raise(tmp_path):
    """轨迹是旁路：写不进去也不能让问答失败。

    用一个「父路径是文件」的非法路径制造写失败，比 chmod 更可靠
    （Windows 下对已打开/只读文件的行为不一致，且文件不存在时 chmod 会直接抛）。
    """
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")  # 父路径是普通文件，无法作为目录
    t = Tracer(blocker / "sub" / "t.jsonl", source="qa")
    t.event("start", question="q")  # 不应抛异常
    t.event("final", status="passed")


def test_demo_and_test_do_not_touch_real_log(tmp_path):
    """回归：demo/test 不得写进 traces.jsonl。"""
    Tracer(trace_path_for(tmp_path, "demo"), source="demo").event("start", question="q")
    Tracer(trace_path_for(tmp_path, "test"), source="test").event("start", question="q")
    assert not (tmp_path / "traces.jsonl").exists()
    assert (tmp_path / "traces.demo.jsonl").exists()
    assert (tmp_path / "traces.test.jsonl").exists()
