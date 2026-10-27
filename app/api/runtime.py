"""API 层的共享单例：配置、检索器、会话库、AuthStore、Engine 工厂。

admin / chat / auth / deps 全部从这里取，避免模块间循环导入。
"""
from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any

from ..auth.store import AuthStore
from ..chat.store import ChatStore
from ..config import Config, load_config
from ..loop.driver import FakeDriver, build_driver
from ..loop.engine import Engine
from ..retrieval.hybrid import Retriever

ROOT = Path(__file__).resolve().parent.parent.parent

_state: dict[str, Any] = {
    "cfg": load_config(),
    "retriever": None,
    "store": None,
    "auth": None,
}
_retriever_lock = threading.RLock()
run_lock = threading.Lock()

_last_denied: dict[str, float] = {}
_denied_lock = threading.Lock()


def cfg() -> Config:
    return _state["cfg"]


def retriever() -> Retriever:
    r = _state["retriever"]
    if r is not None:
        return r
    with _retriever_lock:
        if _state["retriever"] is None:
            _state["retriever"] = Retriever(cfg())
        return _state["retriever"]


def reset_retriever() -> None:
    with _retriever_lock:
        _state["retriever"] = None


def store() -> ChatStore:
    if _state["store"] is None:
        path = Path(cfg().corpus.index_dir).parent / "sessions.db"
        _state["store"] = ChatStore(path if path.is_absolute() else ROOT / path)
    return _state["store"]


def auth() -> AuthStore:
    if _state["auth"] is None:
        path = Path(cfg().auth.db_path)
        if not path.is_absolute():
            path = ROOT / path
        _state["auth"] = AuthStore(path)
    return _state["auth"]


def reset_auth() -> None:
    _state["auth"] = None


def make_engine(mode: str | None = None, overrides: dict | None = None) -> Engine:
    c = copy.deepcopy(cfg())
    if overrides:
        for k, v in overrides.items():
            section, _, field = k.partition(".")
            if field and hasattr(c, section):
                setattr(getattr(c, section), field, v)
    if mode and mode != "auto":
        c.llm.provider = "fake"
        c.llm.fake_mode = mode  # type: ignore[attr-defined]
        driver = FakeDriver(mode=mode)
    else:
        driver = build_driver(c)
        # 只包真实模型：fake 模式用于测试与异常场景演示，不应该被熔断影响。
        if c.guard.enabled:
            from ..guard import BreakerDriver, breaker

            driver = BreakerDriver(driver, breaker())
    return Engine(c, retriever=retriever(), driver=driver)


def sse(obj: dict) -> str:
    import json

    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def note_denied(key: str, ttl: float = 60.0) -> bool:
    """401/403 审计去重：同一 IP+路径 60 秒内只记一次。返回是否应记录。"""
    now = __import__("time").time()
    with _denied_lock:
        last = _last_denied.get(key, 0.0)
        if now - last < ttl:
            return False
        _last_denied[key] = now
        if len(_last_denied) > 5000:
            _last_denied.clear()
            _last_denied[key] = now
        return True
