"""全链路轨迹：一行一事件 JSON，用于复算、误差分析与答辩演示。

可选的 on_event 回调让服务层把同一批事件经 SSE 推给前端，
保证「前端看到的」与「日志记录的」是同一份事实。
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable


class Tracer:
    def __init__(
        self,
        path: str | Path,
        session_id: str | None = None,
        on_event: Callable[[dict], None] | None = None,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.seq = 0
        self.t0 = time.time()
        self.on_event = on_event

    def event(self, kind: str, **payload: Any) -> None:
        self.seq += 1
        rec = {
            "ts": round(time.time() - self.t0, 4),
            "session": self.session_id,
            "seq": self.seq,
            "event": kind,
            **payload,
        }
        with self.path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if self.on_event is not None:
            try:
                self.on_event(rec)
            except Exception:  # pragma: no cover - 回调异常不得影响主流程
                pass
