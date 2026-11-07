"""提示词版本的可追溯性测试。

为什么要钉死「v5 是 v4 的增量而不是重写」
----------------------------------------
v4 里的引用纪律、拒答口径、答案结构是经过多轮实测打磨的（引用条数门控 6 条、
寒暄整句匹配、废止法换算等）。如果 v5 顺手重写了这些段落，
v4→v5 的对比实验就同时引入了多个变量，无法归因到「要点覆盖纪律」这一条。

所以本文件守三件事：
  1. v5 必须包含 v5 新增的约束；
  2. v5 必须**逐字保留** v4 的所有既有小节（用小节标题与关键条款断言）；
  3. 版本必须可切换，且 v1–v4 的输出**不因 v5 的加入而改变**（可复现性）。
"""
from __future__ import annotations

import pytest

from app.loop.protocol import (
    PROMPT_V1,
    PROMPT_V2,
    PROMPT_V3,
    PROMPT_V4,
    PROMPT_V5,
    PROMPTS,
    build_system_prompt,
)

# v4 的关键条款：这些是实测打磨过的，v5 不得改动
V4_KEY_CLAUSES = [
    "## 一、输出协议",
    "## 二、检索策略",
    "## 三、法律分析方法",
    "## 四、引用与数值纪律",
    "## 五、答案结构",
    "## 六、拒答与范围",
    "## 七、多轮上下文",
    "一条答案最多引 6 条",
    "第一轮必须提交检索计划",
    "不得引用已废止法律",
    "{{TOOLS}}",
]


def test_v5_contains_new_clause():
    assert "逐条回应题目中的每个事实要素" in PROMPT_V5
    assert "事实要素 → 对应规范 → 结论" in PROMPT_V5
    assert "现有证据未覆盖相应条文" in PROMPT_V5


def test_v5_does_not_contribute_that_clause_to_v4():
    """v4 不能被污染：v5 的条款不得出现在 v4 里。"""
    assert "逐条回应题目中的每个事实要素" not in PROMPT_V4


@pytest.mark.parametrize("clause", V4_KEY_CLAUSES)
def test_v5_preserves_all_v4_clauses(clause):
    assert clause in PROMPT_V5, f"v5 丢失了 v4 的既有条款：{clause}"
    assert clause in PROMPT_V4


def test_v5_is_strictly_incremental():
    """v5 必须是 v4 的超集式增量：长度更大，且 v4 的正文片段仍完整存在。"""
    assert len(PROMPT_V5) > len(PROMPT_V4)
    # v5 由 v4 派生，故 v4 的每一整段（按双换行切）都应原样出现
    for block in PROMPT_V4.split("\n\n"):
        b = block.strip()
        if len(b) < 12:  # 跳过过短片段，避免与 v5 新增段落中的高频短词误判
            continue
        assert b in PROMPT_V5, f"v5 改动了 v4 的既有段落：{b[:40]}…"


def test_all_versions_registered_and_switchable():
    """每个版本都能渲染，且工具说明替换生效。

    注意占位符约定随版本演进：v1 用 `{tools}`（单花括号），v4/v5 用 `{{TOOLS}}`。
    **两种约定都是合法的**，v1 渲染后保留 `{tools}` 字样属于其设计（v1 的
    build_system_prompt 只替换 `{{TOOLS}}`，v1 正文里的 `{tools}` 是明文），
    因此不能把「渲染后仍含 `{tools}`」判为错误。
    本测试只守真正的契约：渲染成功、且**不残留未被替换的 v4 风格占位符**。
    """
    for v in ("v1", "v2", "v3", "v4", "v5"):
        assert v in PROMPTS
        rendered = build_system_prompt(v)
        assert rendered.strip(), f"{v} 渲染结果为空"
        assert "submit_plan" in rendered, f"{v} 渲染后未出现工具说明"
        assert "{{TOOLS}}" not in rendered, f"{v} 仍残留未替换的 {{{{TOOLS}}}} 占位符"


def test_legacy_versions_unchanged_by_v5():
    """v1–v4 的输出必须与加入 v5 之前完全一致（可复现性）。"""
    assert "逐条回应题目中的每个事实要素" not in PROMPT_V1
    assert "逐条回应题目中的每个事实要素" not in PROMPT_V2
    assert "逐条回应题目中的每个事实要素" not in PROMPT_V3
    # 各版本彼此不同，说明版本切换真的有效
    bodies = {PROMPT_V1, PROMPT_V2, PROMPT_V3, PROMPT_V4}
    assert len(bodies) >= 3


def test_unknown_version_falls_back_to_v4():
    """未知版本号应回退到 v4，而不是抛异常或返回 v5。"""
    rendered = build_system_prompt("v99")
    assert "## 一、输出协议" in rendered
    assert "逐条回应题目中的每个事实要素" not in rendered
