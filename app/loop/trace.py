"""全链路轨迹：一行一事件 JSON，用于复算、误差分析与答辩演示。

可选的 on_event 回调让服务层把同一批事件经 SSE 推给前端，
保证「前端看到的」与「日志记录的」是同一份事实。

三个必须守住的约定
------------------
1. **写入要加锁**。`chat.py` 的流式路由用自建线程跑 Engine，同一进程内多个
   Tracer 会并发写同一个 `traces.jsonl`。此前每次 `open("a")` 单独写一行，
   行内数据量大于一次 write 时会被另一个线程插进来——实测在真实日志里留下过
   1 行被截断的损坏 JSON（第 13839 行，前面半句属于上一个事件）。
   损坏行会让「一行一事件、可复算」这个前提失效，进而使基于日志的统计全部不可信。
2. **来源要可区分**。同一份 `traces.jsonl` 混进了 CLI demo、单元测试、真实问答
   与评测四种来源。此前统计「通过率」时无法剔除重复的 demo 题
   （单题重复 648 次，占 38% 的样本），得出的 91.1% 不具备证据效力。
   现在每行带 `source`，不同来源也可以直接落到不同文件。
3. **轨迹失败不能影响问答**。写盘与回调的任何异常都被吞掉。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

# 每个文件一把锁。用模块级字典而不是全局单锁：
# 评测跑批与线上问答写不同文件时不该互相阻塞。
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()

# 允许的来源。落库后被统计脚本按来源过滤，未知来源一律归入 other，
# 避免拼错一个词就悄悄污染「真实问答」这一档。
SOURCES = ("chat", "qa", "eval", "demo", "test", "verify", "external", "other")


def _lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


def trace_path_for(trace_dir: str | Path, source: str) -> Path:
    """按来源决定落哪个文件。

    真实问答（chat/qa）写 `traces.jsonl`，与历史路径保持一致；
    其余来源各写独立文件，这样 `logs/traces.jsonl` 永远是「真实运行的纯净样本」，
    直接拿去算通过率不会被 demo 与测试稀释。
    """
    d = Path(trace_dir)
    if source in ("chat", "qa", "", "other"):
        return d / "traces.jsonl"
    return d / f"traces.{source}.jsonl"


class Tracer:
    def __init__(
        self,
        path: str | Path,
        session_id: str | None = None,
        on_event: Callable[[dict], None] | None = None,
        source: str = "qa",
    ) -> None:
        self.path = Path(path)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except Exception:  # pragma: no cover
            # 目录建不出来不能影响问答：构造失败会让整次作答崩在「记录日志」这一步，
            # 而轨迹只是旁路。真正写不进去时 event() 自己也会静默。
            pass
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.seq = 0
        self.t0 = time.time()
        self.on_event = on_event
        self.source = source if source in SOURCES else "other"

    def event(self, kind: str, **payload: Any) -> None:
        self.seq += 1
        rec = {
            "ts": round(time.time() - self.t0, 4),
            "session": self.session_id,
            "seq": self.seq,
            "event": kind,
            "source": self.source,
            **payload,
        }
        from ..observe.context import is_private_evaluation

        if is_private_evaluation():
            if self.on_event is not None:
                try:
                    self.on_event(rec)
                except Exception:  # 采集失败不能改变判题
                    pass
            return
        # 锁内完成「序列化 + 单次 write」：序列化也在锁内，
        # 避免大对象在锁外序列化后仍被另一个线程的写插进来。
        try:
            line = json.dumps(rec, ensure_ascii=False) + "\n"
            with _lock_for(self.path):
                with self.path.open("a", encoding="utf-8", newline="\n") as f:
                    f.write(line)
        except Exception:  # pragma: no cover - 轨迹写失败不能影响问答
            pass
        # 双写：JSONL 是可复算的原始事实源，观测库只是可查询的索引。
        # 写入失败必须静默——轨迹记录不能成为问答失败的原因。
        try:
            from ..observe import record_event

            record_event(rec)
        except Exception:  # pragma: no cover - 观测旁路，任何异常都不影响主流程
            pass
        if self.on_event is not None:
            try:
                self.on_event(rec)
            except Exception:  # pragma: no cover - 回调异常不得影响主流程
                pass
