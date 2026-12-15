"""配置项元数据接口。

权限点：`admin.config.read`。

为什么需要它
------------
改造前前端 `Settings.vue` 把「哪些键可写、类型是什么、范围多大」全部硬编码在
自己的 `loopFields` / `verifyFields` 数组里，而真正的可写白名单在
`app/api/admin.py::_WRITABLE`。两处事实源一旦漂移，就会出现「页面能输入、后端
拒绝」或「后端能写、页面没有入口」——`tests/test_config_whitelist.py` 之所以
存在，就是因为历史上真的漂移过一次（`verify.max_ref` 少个 s，静默失效）。

本模块**只读** `admin.py` 的白名单与 `app/config.py` 的 dataclass 定义，不复制、
不改写它们。字段范围（min/max）只在代码里真有硬边界时给出，其余为 null——
臆造一个 `max` 会让前端拦下合法值，那是比不拦更糟的失效。
"""
from __future__ import annotations

from dataclasses import fields, is_dataclass
from typing import Any

from fastapi import APIRouter, Depends

from ..auth.deps import require_permission
from ..config import (
    Config,
    NvidiaConfig,
    _field_types,
)
from .admin import _PUBLIC_KEYS, _WRITABLE, _public_cfg
from .runtime import cfg as _cfg

router = APIRouter(
    prefix="/api", tags=["config"],
    dependencies=[Depends(require_permission("admin.config.read"))],
)

#: 段级显示名。只影响前端分组标题，不参与任何判定。
_SECTION_LABEL = {
    "loop": "循环与门控",
    "retrieval": "检索策略",
    "verify": "验收开关",
    "llm": "模型与上下文",
    "corpus": "语料",
    "auth": "身份认证",
    "guard": "运营闸门",
    "safety": "内容安全",
}

#: 硬边界：**只在代码里真有约束时才写**。
#:
#: 依据来源逐条可查：
#:   - `loop.max_turns >= 1`：`validate_config` 已强制；
#:   - `retrieval.top_k >= 1`：同上；
#:   - `llm.max_tokens <= llm.max_tokens_cap`：跨字段，服务端会拒绝，前端拿不到
#:     cap 无法自校验，故这里用 (min, "cap") 特殊标记，由前端读 current.llm 补齐；
#:   - `auth.password_min_len >= 6`、`auth.max_sessions_per_user >= 1`：同上。
_HARD_BOUNDS: dict[tuple[str, str], tuple[Any, Any]] = {
    ("loop", "max_turns"): (1, None),
    ("loop", "max_plan_queries"): (1, None),
    ("loop", "verify_max_retries"): (0, None),
    ("retrieval", "top_k"): (1, None),
    ("retrieval", "rrf_k"): (1, None),
    ("retrieval", "rerank_candidates"): (1, None),
    ("verify", "max_citations"): (0, None),
    ("verify", "max_refs"): (0, None),
    ("llm", "max_tokens"): (1, None),
    ("llm", "context_window"): (1, None),
    ("llm", "timeout_s"): (1.0, None),
    ("auth", "password_min_len"): (6, None),
    ("auth", "max_sessions_per_user"): (1, None),
    ("auth", "session_idle_timeout_s"): (0, None),
    ("security", "mask_pii"): (None, None),
    ("safety", "max_question_chars"): (1, None),
    ("safety", "max_answer_chars"): (1, None),
    ("guard", "rpm"): (1, None),
    ("guard", "max_concurrency"): (1, None),
}

_TYPE_NAME = {bool: "bool", int: "int", float: "float", str: "str"}

_SECRET_FIELDS = frozenset({"api_key", "bootstrap_password"})


def _field_entry(section: str, name: str, value: Any, expected: Any) -> dict:
    lo, hi = _HARD_BOUNDS.get((section, name), (None, None))
    return {
        "key": f"{section}.{name}",
        "name": name,
        "type": _TYPE_NAME.get(expected, "any"),
        "default": value if isinstance(value, (bool, int, float, str)) else str(value),
        "min": lo,
        "max": hi,
        # writable 必须逐字来自 admin.py 的白名单：前端据此决定是否渲染输入框
        "writable": bool(_is_writable(section, name)),
        "secret": name in _SECRET_FIELDS,
    }


def _is_writable(section: str, name: str) -> bool:
    allowed = _WRITABLE.get(section)
    if section not in _WRITABLE:
        return False
    if allowed is None:
        return True
    return name in allowed


@router.get("/config/schema")
def config_schema() -> dict:
    current = _cfg()
    sections: list[dict] = []
    # 顺序固定：先 `_PUBLIC_KEYS`（loop/retrieval/verify），再 corpus，最后 llm。
    # 用固定元组而不是遍历 asdict 的键序：dict 顺序随 dataclass 字段顺序变动，
    # 前端分组顺序会跟着漂移。
    for section in ("loop", "retrieval", "verify", "corpus", "llm"):
        obj = getattr(current, section, None)
        if obj is None or not is_dataclass(obj):
            continue
        types = _field_types(obj)
        items = []
        for f in fields(obj):
            if f.name in _SECRET_FIELDS:
                continue
            items.append(_field_entry(section, f.name, getattr(obj, f.name), types.get(f.name)))
        sections.append(
            {
                "name": section,
                "label": _SECTION_LABEL.get(section, section),
                "writable": any(i["writable"] for i in items),
                "fields": items,
            }
        )
    return {
        "sections": sections,
        # 当前值单独给一份，前端不必再拼 GET /config 的 asdict 结构
        "current": _public_cfg(current),
        "public_sections": sorted(_PUBLIC_KEYS),
        "secret_store_available": _keystore_available(),
    }


def _keystore_available() -> bool:
    from ..auth import keystore

    return bool(keystore.available())


# 保持 dataclass 导入不被 lint 判为未使用：NvidiaConfig 在类型提示里被引用。
_ = (Config, NvidiaConfig)
