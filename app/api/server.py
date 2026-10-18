"""Web 服务层：FastAPI + SSE。

事件序：start -> (decision/search/evidence_delta)* -> verify -> final -> done
前端按事件类型渲染「检索过程窗」，终答后展示可跳转的引用清单。
"""
from __future__ import annotations

import json
import queue
import threading
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from ..config import load_config
from ..loop.engine import Engine
from ..retrieval.hybrid import Retriever

ROOT = Path(__file__).resolve().parent.parent.parent

app = FastAPI(title="民法典民事法律智能问答系统", version="0.1.0")

_lock = threading.Lock()
_cfg = load_config()
_retriever: Retriever | None = None


def get_engine() -> Engine:
    global _retriever
    if _retriever is None:
        _retriever = Retriever(_cfg)
    return Engine(_cfg, retriever=_retriever)


class AskRequest(BaseModel):
    question: str


PROGRESS_TEXT = {
    "start": "开始处理",
    "decision": "模型决策",
    "search": "执行检索",
    "evidence_delta": "证据入池",
    "verify": "确定性验收",
    "gate_triggered": "门控触发",
    "blocked": "超出咨询范围",
    "final": "生成终答",
}


@app.get("/api/health")
def health() -> dict:
    return {
        "ok": True,
        "index": str(_cfg.index_path),
        "exists": _cfg.index_path.exists(),
        "provider": _cfg.llm.provider,
    }


@app.post("/api/ask")
def ask(req: AskRequest) -> dict:
    with _lock:
        res = get_engine().run(req.question)
    return res.to_dict()


@app.get("/api/ask/stream")
def ask_stream(question: str) -> StreamingResponse:
    def gen():
        q: queue.Queue = queue.Queue()

        def sink(rec: dict) -> None:
            kind = rec.get("event", "")
            if kind in {"decision", "search", "verify", "gate_triggered", "evidence_delta", "blocked"}:
                q.put({"type": "progress", "stage": kind, "label": PROGRESS_TEXT.get(kind, kind), "detail": rec})

        def work() -> None:
            try:
                with _lock:
                    res = get_engine().run(question, on_event=sink)
                q.put({"type": "result", "data": res.to_dict()})
            except Exception as e:  # noqa: BLE001
                q.put({"type": "error", "message": str(e)})
            finally:
                q.put(None)

        threading.Thread(target=work, daemon=True).start()
        yield _sse({"type": "progress", "stage": "start", "label": "开始处理"})
        while True:
            try:
                item = q.get(timeout=15)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            if item is None:
                break
            yield _sse(item)
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (Path(__file__).parent / "index.html").read_text(encoding="utf-8")
