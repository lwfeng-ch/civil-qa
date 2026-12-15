# -*- coding: utf-8 -*-
"""`app/loop/observation.py` 拆包守卫：导出齐全 + engine 是**同一对象**的 re-export。

为什么这些用例必须存在
----------------------
1. **拆包不许拆出两份实现**。`engine.py` 用 `from .observation import (...)` 显式
   re-export；若有人图省事写成 `from . import observation` + `observation.f()`，
   或者搬运时把某个函数又抄回 engine.py 一份，那么「改文案只有一处事实源」这个
   拆包的唯一目的就破产了——改了一边、另一边行为不变，且没有任何测试会红。
   本文件用 `is` 同一性比较钉死这一点（`==` 不够：两个内容相同的 list 常量会相等
   但非同源，`frozenset` 尤其容易骗过 `==`）。
2. **既有导入路径必须逐字继续可用**。`tests/test_observation_rank_first.py`、
   `tests/test_no_citation_rescue_message.py`、`tests/test_final_backfill.py` 用的都是
   `from app.loop.engine import <name>`；那不是「顺便支持」的用法，是本次拆包的
   兼容性契约，故这里用同样的写法实测一遍。
3. **不许循环 import**。`observation.py` 若 import engine.py，engine 的导入期就会
   半初始化失败；且本簇函数必须是纯函数（只吃参数、不读引擎状态）。

搬迁本身是逐字节比对过的（6 段源码块在原文件与 goal 文件中完全一致），
本文件负责钉住「之后不会被改回两份实现」。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.loop import engine, observation

#: 必须从 engine.py 显式 re-export、且在 observation.py 里有唯一实现的全部名字。
MOVED_NAMES = (
    "observation_rank_first_on",
    "observation_total_chars",
    "select_observation_items",
    "render_observation_blocks",
    "escalation_block",
    "no_citation_rescue_message",
    "LONG_COLLAPSE_CHARS",
    "NO_CITATION_OFFER_LIMIT",
    "OBSERVATION_LIMIT",
    "OBSERVATION_MUST_KEEP",
    "OBSERVATION_RANK_FIRST_ENV",
    "OBSERVATION_TOTAL_CHARS_ENV",
    "_TRUTHY_VALUES",
)

#: 函数名 → observation.py 里必须存在的可调用对象。
FUNCS = (
    "observation_rank_first_on",
    "observation_total_chars",
    "select_observation_items",
    "render_observation_blocks",
    "escalation_block",
    "no_citation_rescue_message",
)

#: 常量名 → 期望类型。值由既有用例钉住（`tests/test_no_citation_rescue_message.py`
#: 与 `tests/test_observation_rank_first.py` 已分别断言 100 / 6 / 12），
#: 此处只重复确认「搬过来以后类型没变」，不另立第二套数值事实源。
CONSTS = {
    "LONG_COLLAPSE_CHARS": int,
    "NO_CITATION_OFFER_LIMIT": int,
    "OBSERVATION_LIMIT": int,
    "OBSERVATION_MUST_KEEP": int,
    "OBSERVATION_RANK_FIRST_ENV": str,
    "OBSERVATION_TOTAL_CHARS_ENV": str,
    "_TRUTHY_VALUES": frozenset,
}


# ---------------------------------------------------------------- observation 侧


@pytest.mark.parametrize("name", FUNCS)
def test_observation_module_exposes_callable(name):
    """新模块必须真的提供这些函数（而不是靠 engine 那边的旧定义兜底）。"""
    assert hasattr(observation, name), f"observation.py 缺少 {name}"
    assert callable(getattr(observation, name)), name


@pytest.mark.parametrize("name,typ", sorted(CONSTS.items()))
def test_observation_module_exposes_const_with_type(name, typ):
    """常量存在且类型正确（`_TRUTHY_VALUES` 必须是 frozenset，不能退化成 set/list）。"""
    assert hasattr(observation, name), f"observation.py 缺少 {name}"
    got = getattr(observation, name)
    assert isinstance(got, typ), f"{name} 类型应为 {typ}，实际 {type(got)}"


# ---------------------------------------------------------------- engine 侧 re-export


@pytest.mark.parametrize("name", MOVED_NAMES)
def test_engine_reexports_are_the_same_object(name):
    """`app.loop.engine.<name> is app.loop.observation.<name>` —— 拆包的核心契约。

    用 `is` 而不是 `==`：这份断言要证明的是「只有一份实现、engine 只是转发」，
    而不是「两边内容碰巧一样」。若有人把函数体抄回 engine.py，`is` 立刻变红。
    """
    assert hasattr(engine, name), f"engine.py 不再导出 {name}（既有导入路径会断）"
    assert hasattr(observation, name), f"observation.py 缺少 {name}"
    assert getattr(engine, name) is getattr(observation, name), (
        f"{name} 在 engine 与 observation 里不是同一对象："
        "说明存在两份实现，或 engine 侧不是显式 re-export"
    )


def test_engine_does_not_define_moved_names_itself():
    """源码级否定断言：engine.py 里不得再出现这些名字的 `def` / 赋值。

    这是 `is` 断言的补充（`is` 能挡住「抄一份函数」，但挡不住抄一份**没人用**的
    死副本；死副本会在下一次改文案时误导读者）。
    """
    src = Path(engine.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    defined = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    defined.add(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined.add(node.target.id)
    leftovers = sorted(defined & set(MOVED_NAMES))
    assert leftovers == [], f"engine.py 仍有这些名字的定义（应为纯 re-export）：{leftovers}"


def test_observation_does_not_import_engine():
    """禁止循环 import：observation.py 不得 import engine（否则导入期即失败）。"""
    src = Path(observation.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            # `from .engine import x` 的 module 是 "engine"（相对导入，level>=1）
    bad = sorted(
        m for m in imported if m == "engine" or m.endswith(".engine")
    )
    assert bad == [], f"observation.py 不得 import engine（循环 import）：{bad}"


# ---------------------------------------------------------------- 既有导入用法仍可用


def test_existing_engine_import_paths_still_work():
    """照抄既有测试的导入写法，证明兼容性契约成立。

    前两条与 `tests/test_observation_rank_first.py` / `test_final_backfill.py` 同形，
    第三条与 `tests/test_no_citation_rescue_message.py` 的 `from app.loop import engine` 同形。
    """
    from app.loop.engine import (  # noqa: F401  （导入本身即断言）
        OBSERVATION_LIMIT,
        OBSERVATION_MUST_KEEP,
        OBSERVATION_RANK_FIRST_ENV,
        OBSERVATION_TOTAL_CHARS_ENV,
        observation_rank_first_on,
        observation_total_chars,
        render_observation_blocks,
        select_observation_items,
    )
    from app.loop.engine import (  # noqa: F401
        LONG_COLLAPSE_CHARS,
        NO_CITATION_OFFER_LIMIT,
        escalation_block,
        no_citation_rescue_message,
    )

    assert OBSERVATION_MUST_KEEP == 6
    assert OBSERVATION_LIMIT == 12
    assert observation_rank_first_on({}) is False
    assert observation_rank_first_on({OBSERVATION_RANK_FIRST_ENV: "1"}) is True
    assert observation_total_chars(12000, {}) == 12000 * OBSERVATION_LIMIT
    assert observation_total_chars(
        12000, {OBSERVATION_TOTAL_CHARS_ENV: "30000"}
    ) == 30000
    assert LONG_COLLAPSE_CHARS == 100
    assert escalation_block(1, 6, 31) == ""
    assert "可直接引用" in no_citation_rescue_message(["《民法典》#第577条"])
    blocks, kept, dropped = render_observation_blocks(
        [{"id": "a", "text": "正文"}], per_item_cap=100, total_cap=10 ** 6
    )
    assert kept == ["a"] and dropped == [] and len(blocks) == 1
    assert [r["id"] for r in select_observation_items([])] == []


def test_moved_docstrings_are_preserved_verbatim():
    """决策记录不能因搬运而丢失：几个关键 docstring 的原文片段必须还在。

    这里只钉「标志性句子还在」，不是全文比对（全文比对在搬运时已按源码块逐字节做过；
    用例里再抄一遍全文只会变成两份需要同步维护的事实源）。
    """
    assert "排名优先" in (observation.select_observation_items.__doc__ or "")
    assert "永远至少回填 1 条" in (
        observation.render_observation_blocks.__doc__ or ""
    )
    assert "升级提示" in (observation.escalation_block.__doc__ or "")
    assert "取证" in (observation.no_citation_rescue_message.__doc__ or "")
    # 这次拆包不改变函数身份：engine 侧拿到的是同一个 `__doc__`。
    assert engine.escalation_block.__doc__ is observation.escalation_block.__doc__
    assert engine.no_citation_rescue_message.__doc__ is (
        observation.no_citation_rescue_message.__doc__
    )
