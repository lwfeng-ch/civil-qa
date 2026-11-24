# -*- coding: utf-8 -*-
"""提示词版本族的统一契约。

合并来源（原 7 个文件、70 个用例）
--------------------------------
tests/test_prompt_versions.py、test_prompt_v5.py、test_prompt_v8.py、
test_prompt_v9.py、test_prompt_v10.py、test_prompt_v10_coupling.py、
test_prompt_attestation.py。

合并理由：同一个事实（默认版本是 v4、显式 CIVIL_QA_PROMPT 优先、{{TOOLS}} 已渲染、
v1–v9 是不可改的历史快照）被 5–8 个文件各自断言一遍，跑一次全量要重复渲染几十遍
同一批字符串，收益为零。这里按**契约**组织、版本差异交给 parametrize，
每条契约只留一处断言。

四条硬边界（改动必须同时满足）
----------------------------
1. 默认版本仍是 v4；v5 / v8 / v9 / v10 只能由环境变量显式选择。
2. v1–v9 是历史快照：渲染结果逐字不变（字符数 + sha256 前 8 位），
   且不受 `CIVIL_QA_GEN_DISCIPLINE` 影响。
3. 派生关系：v5 是 v4 的字符串增量、v9 是 v8 的严格子集、v10 是 v4 的子集加一节。
4. v10 的纪律条款由 `CIVIL_QA_GEN_DISCIPLINE` 把关：关掉时 v10 渲染与 v4 逐字相等
   （2026-11-15 实测：无条件插入纪律条款让同 12 题 11/12 → 6/12，伤害在格式层）。
"""
from __future__ import annotations

import hashlib
import inspect
import os

import pytest

from app.loop import discipline, protocol
from app.loop.fc import FC_PROMPT_VERSION, activate_prompt, fc_enabled
from app.loop.protocol import (
    PROMPTS,
    PROMPT_V4,
    PROMPT_V5,
    PROMPT_V10,
    PROMPT_VERSION,
    build_system_prompt,
    resolve_render_version,
    tools_block,
    v10_discipline_on,
)

CLAUSE_HEAD = "## 五之四、生成纪律（v10 新增）"

#: 纪律段的标志性短语：开关关掉时这些一个都不许出现在渲染结果里。
DISCIPLINE_MARKERS = (
    "作答前先在内部拆解",
    "answer_type",
    "required_points",
    "unknown_facts",
    "明确结论 → 法律依据 → 适用分析 → 责任后果 → 例外与限制",
    "必须正面回答被问的法律定性",
    "要点缺失优先定向补答",
)

ALL_VERSIONS = ("v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10")
LEGACY = ("v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9")

#: v2 起沿用的那句话（v1 措辞不同，故不在断言范围内）。
JSON_ONLY = "1. 每次只输出一个 JSON 对象，不要解释、不要前后缀、不要 Markdown 代码块。"

#: 2026-11-15 实测快照（v1–v9 在两个开关状态下完全一致）。
LEGACY_CHARS = {
    "v1": 800,
    "v2": 2012,
    "v3": 2876,
    "v4": 3509,
    "v5": 3947,
    "v6": 4268,
    "v7": 4284,
    "v8": 4536,
    "v9": 4497,
}
LEGACY_FP = {
    "v1": "fec27113",
    "v2": "d31a2128",
    "v3": "34d7a3b0",
    "v4": "ee8f1834",
    "v5": "6337726c",
    "v6": "ec4324f0",
    "v7": "6a6b0e57",
    "v8": "b2cc58e9",
    "v9": "036aec10",
}

_ENV_NAMES = (
    "CIVIL_QA_PROMPT",
    "CIVIL_QA_GEN_DISCIPLINE",
    "CIVIL_QA_FC",
    "CIVIL_QA_JSON_MODE",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """每个用例前后都清干净。

    `fc.activate_prompt()` 直接写 `os.environ`（不是 monkeypatch），用例结束时
    monkeypatch 不会撤销它；不显式 pop 就会漏到后面的测试文件，症状是别的文件
    莫名其妙地看到 CIVIL_QA_PROMPT=v9。
    """
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    yield
    for name in _ENV_NAMES:
        os.environ.pop(name, None)


def _fp(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


# ------------------------------------------------------------ 注册与可切换


@pytest.mark.parametrize("version", ALL_VERSIONS)
def test_every_version_registered_and_renders_tools(version):
    """每个版本都能取到并渲染成功，且 {{TOOLS}} 真的被工具清单替换。

    缺版本或占位符未被替换都是「沉默失效」：模型看不到可用工具名，也不报错。
    """
    assert version in PROMPTS, f"{version} 未注册"
    rendered = build_system_prompt(version)
    assert rendered.strip(), f"{version} 渲染结果为空"
    assert "{{TOOLS}}" not in rendered, f"{version} 仍残留未替换的 {{{{TOOLS}}}}"
    # v1 用单花括号 `{tools}`（历史设计，渲染不替换字面量），工具清单不由渲染注入；
    # 对 v1 断言工具名会出现，等于把历史设计判成缺陷——故只对 v2 起的版本做此断言。
    if version != "v1":
        for name in ("submit_plan", "search_knowledge", "submit_answer"):
            assert name in rendered, f"{version} 里没有工具 {name}"


def test_unknown_version_falls_back_to_v4():
    """未知版本不能静默给出空提示词——那会让模型完全失去约束。"""
    rendered = build_system_prompt("v99")
    assert len(rendered) > 500
    assert "## 一、输出协议" in rendered
    assert "## 五之四、生成纪律" not in rendered


# ------------------------------------------------------------ 默认值与优先级


def test_default_version_is_v5(monkeypatch):
    """不设任何环境变量时默认为 v5（2026-11-24 经 E1 实验裁决）。

    变更依据：30 题二维分层同题配对，v5 相对 v4 的 gold_cover +0.133（+4 题、
    丢失 0）、precision +0.055、recall +0.077、kp +0.040，代价 completion −1 题
    （T61 引用超限）与 token +29%；见 `reports/eval-e1-2026-11-24.md`。

    与原契约的关系：原测试锁「默认值不得悄悄改」，防的是无证据的顺手改动。
    本次是**有实验证据的显式裁决**，且历史跑批的可复现性由显式
    `CIVIL_QA_PROMPT=v4` 保证（最后一条断言仍然钉着源码字面量，防止改回）。
    """
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    assert PROMPT_VERSION == "v5"
    assert protocol.current_version() == "v5"
    assert build_system_prompt() == build_system_prompt("v5")
    assert 'os.getenv("CIVIL_QA_PROMPT", "v5")' in inspect.getsource(protocol)


def test_explicit_prompt_version_wins_over_fc(monkeypatch):
    """显式 CIVIL_QA_PROMPT 不能被 activate_prompt 覆盖（诊断复现要能钉住 v5/v6）。"""
    monkeypatch.setenv("CIVIL_QA_FC", "1")
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v5")
    assert activate_prompt() == "v5"
    assert os.getenv("CIVIL_QA_PROMPT") == "v5"
    assert build_system_prompt() == PROMPTS["v5"].replace("{{TOOLS}}", tools_block())


def test_fc_activation_makes_prompt_version_visible(monkeypatch):
    """FC 开且未显式指定版本时，activate_prompt 后自证读到的必须是 FC 版本。

    回归背景：自证打印原本在 run_eval() 之前，而 activate_prompt() 在
    build_driver() 里才触发，于是同一份报告里出现两个版本号（首行 v4、
    summary v9）——自证自己打印错了，判据就失效了。
    """
    monkeypatch.setenv("CIVIL_QA_FC", "1")
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    assert fc_enabled() is True

    assert activate_prompt() == FC_PROMPT_VERSION
    assert os.getenv("CIVIL_QA_PROMPT") == FC_PROMPT_VERSION
    assert build_system_prompt() == PROMPTS[FC_PROMPT_VERSION].replace("{{TOOLS}}", tools_block())


# ------------------------------------------------------ v1–v9 历史快照
def test_fc_off_keeps_default_v5(monkeypatch):
    """FC 关闭时默认版本为 v5（2026-11-24 裁决），且不被 FC 激活逻辑改写。"""
    monkeypatch.delenv("CIVIL_QA_FC", raising=False)
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    assert fc_enabled() is False
    assert protocol.current_version() == "v5"


@pytest.mark.parametrize("version", LEGACY)
def test_legacy_render_snapshot_unchanged(monkeypatch, version):
    """v1–v9 是不可改的历史快照：字符数 + 指纹双钉，且纪律开关不影响它们。"""
    off = build_system_prompt(version)
    assert len(off) == LEGACY_CHARS[version], version
    assert _fp(off) == LEGACY_FP[version], version

    monkeypatch.setenv("CIVIL_QA_GEN_DISCIPLINE", "1")
    on = build_system_prompt(version)
    assert on == off, f"{version} 的渲染结果被纪律开关改变了"


def test_history_versions_untouched_by_later_versions():
    """后加版本（v10 的纪律段）不得渗进历史版本，也不得抹掉 v4 的既有小节。"""
    for version in LEGACY:
        assert CLAUSE_HEAD not in PROMPTS[version], version
    assert "## 输出格式" not in PROMPTS["v9"]
    assert "## 输出格式" in PROMPTS["v4"]
    assert CLAUSE_HEAD in PROMPT_V10
    assert CLAUSE_HEAD not in PROMPT_V4
    assert "一条答案最多引 6 条" in PROMPT_V10


# ------------------------------------------------------------ v5 派生关系


def test_v5_is_strict_incremental_over_v4():
    """v5 = PROMPT_V4.replace(...)：替换必须真的命中，且只增不改。

    防的是 `str.replace` 锚点失效后**静默返回原文**——v5 退化成 v4 却不报错，
    评测看到「v5 没提升」会得出完全错误的归因。
    """
    assert PROMPT_V5 != PROMPT_V4, "v5 与 v4 完全相同：替换锚点已失效（静默退化）"
    assert len(PROMPT_V5) > len(PROMPT_V4)
    assert "逐条回应" in PROMPT_V5
    assert "逐条回应题目中的每个事实要素" not in PROMPT_V4

    # 只增不改：v4 的每一整段（按双换行切）都应原样出现在 v5 里
    for block in PROMPT_V4.split("\n\n"):
        b = block.strip()
        if len(b) < 12:  # 跳过过短片段，避免与 v5 新增段落里的高频短词误判
            continue
        assert b in PROMPT_V5, f"v5 改动了 v4 的既有段落：{b[:40]}…"

    # 新条款必须落在「五、答案结构」之后、「六、拒答与范围」之前
    i_five = PROMPT_V5.find("## 五、答案结构")
    i_clause = PROMPT_V5.find("逐条回应")
    i_six = PROMPT_V5.find("## 六、拒答与范围")
    assert i_five < i_clause < i_six, "新增条款位置不对：应在五之后、六之前"


def test_v5_clause_does_not_raise_citation_limit():
    """v5 的新条款必须自己声明「不增加引用数量」。

    为什么值得单独钉住（2026-11-16 覆盖率对账发现这条守卫在合并中丢失）：
    「逐条回应」会诱导模型按要素逐条给引用，方向与 `max_refs=6` 门控相反。
    正文里那句自我约束是唯一的对齐声明（`protocol.py:284`），一旦被顺手删掉，
    渲染层与门控层就会悄悄打架——两边都不会报错。
    """
    assert "不增加引用数量" in PROMPT_V5 or "不得增加引用数量" in PROMPT_V5
    assert "一条答案最多引 6 条" in PROMPT_V5


@pytest.mark.parametrize("version", ALL_VERSIONS)
def test_render_is_idempotent(version):
    """同一版本连续渲染必须逐字相等。

    多轮会话里每轮都会重新 `build_system_prompt()`；若渲染带任何顺序依赖
    （dict/set 迭代顺序、随机、时间戳），同一会话前后两轮的提示词就会漂移，
    表现为「同一题重跑结论不同」。这种漂移不报错，只会污染配对实验。
    """
    assert build_system_prompt(version) == build_system_prompt(version), version


# --------------------------------------------------------- v8 → v9 派生


def test_v8_v9_derivation_chain():
    """v8 换掉 JSON-only 硬约束，v9 再从 v8 删掉「## 输出格式」示例行（只删不增）。

    依据 reports/FC诊断-2026-11-15.md §8 的分段消融：压制 tool_calls 的不是那句
    「每次只输出一个 JSON 对象」，而是独立成行的 `{"tool": ...}` 示例。
    """
    v8 = build_system_prompt("v8")
    v9 = build_system_prompt("v9")

    # v8：JSON-only 约束清零，但仍保留 JSON 回退格式（端点不支持 tools 时不能失明）
    assert v8.count(JSON_ONLY) == 0
    assert "原生工具调用" in v8 and "必须用工具调用提交决策" in v8
    assert '{"tool"' in v8

    # v9：删掉独立示例行，但「该用工具」这个要求不能跟着消失
    assert "## 输出格式" not in v9
    stray = [ln for ln in v9.splitlines() if ln.strip().startswith('{"tool"')]
    assert not stray, f"v9 仍残留独立的 JSON 示例行：{stray[:2]}"
    assert "必须用工具调用提交决策" in v9

    # v9 是 v8 的严格子集：更短，且没有 v8 之外的行
    v8_lines = {ln for ln in v8.splitlines() if ln.strip()}
    v9_lines = {ln for ln in v9.splitlines() if ln.strip()}
    assert len(v9_lines) < len(v8_lines), "v9 应比 v8 短（删掉了示例行）"
    assert not v9_lines - v8_lines, f"v9 出现了 v8 里没有的行：{sorted(v9_lines - v8_lines)[:3]}"

    # v2–v7 仍带着那句 JSON-only 约束（历史快照，不许被顺手改掉）
    for version in ("v2", "v4", "v5", "v6", "v7"):
        assert build_system_prompt(version).count(JSON_ONLY) == 1, version


# ------------------------------------------- v10 纪律条款解耦（开关把关）


def test_v10_discipline_off_renders_exactly_like_v4():
    """纪律关时 v10 与 v4 渲染**逐字相等**，既不额外加格式要求也不删既有小节。

    2026-11-15 实测：纪律条款原被无条件插进 v10 正文，「选了 v10 但没开纪律」
    的每题都白挨一条格式层指令（同 12 题 11/12 → 6/12，4 次 protocol_failure
    + 2 次 repeated_answer）。
    """
    off = build_system_prompt("v10")
    v4 = build_system_prompt("v4")
    assert off == v4
    assert off == PROMPT_V4.replace("{{TOOLS}}", tools_block("v4"))
    assert len(off) == LEGACY_CHARS["v4"]
    assert _fp(off) == LEGACY_FP["v4"]
    for marker in DISCIPLINE_MARKERS:
        assert marker not in off, marker
    assert "## 五、答案结构" in off and "## 六、拒答与范围" in off
    assert resolve_render_version("v10") == "v4"


def test_v10_discipline_on_inserts_clause_once(monkeypatch):
    """纪律开时 v10 正文含纪律段且只含一次，渲染版本重新映射回 v10。"""
    monkeypatch.setenv("CIVIL_QA_GEN_DISCIPLINE", "1")
    on = build_system_prompt("v10")
    assert on.count(CLAUSE_HEAD) == 1
    for marker in DISCIPLINE_MARKERS:
        assert marker in on, marker
    assert on == PROMPT_V10.replace("{{TOOLS}}", tools_block("v10"))
    assert resolve_render_version("v10") == "v10"


def test_v10_discipline_on_does_not_touch_v4_or_v9(monkeypatch):
    """纪律开只影响 v10：v4 / v9 渲染逐字不变（版本映射只重映射 v10）。"""
    before = {v: build_system_prompt(v) for v in ("v4", "v9")}
    monkeypatch.setenv("CIVIL_QA_GEN_DISCIPLINE", "1")
    for version, old in before.items():
        assert build_system_prompt(version) == old, version
    assert CLAUSE_HEAD not in build_system_prompt("v4")

    for version in ("v1", "v2", "v3", "v5", "v6", "v7", "v8"):
        assert resolve_render_version(version) == version, version


def test_v10_is_incremental_over_v4():
    """v10 由 v4 派生（不是由 v9）：只增加一节，不重写既有小节。"""
    assert len(PROMPT_V10) > len(PROMPT_V4)
    for block in PROMPT_V4.split("\n\n"):
        b = block.strip()
        if len(b) < 12:
            continue
        assert b in PROMPT_V10, f"v10 改动了 v4 的既有段落：{b[:40]}"


@pytest.mark.parametrize("raw", ["", "0", "1"])
def test_switch_reads_same_truthy_set_as_discipline(monkeypatch, raw):
    """提示词侧的渲染开关必须与引擎侧消费开关同判：两处各写一份真值集合必然漂移。"""
    if raw == "":
        monkeypatch.delenv("CIVIL_QA_GEN_DISCIPLINE", raising=False)
    else:
        monkeypatch.setenv("CIVIL_QA_GEN_DISCIPLINE", raw)
    assert v10_discipline_on() == discipline.switch_on()


def test_no_str_format_in_protocol():
    """提示词正文含大量花括号，用 str.format 会在渲染时炸——只允许 replace。"""
    assert "str.format(" not in inspect.getsource(protocol)


# --------------------------------------------------- 自证三件套（版本+指纹+模型）


def test_prompt_identity_distinguishes_versions(monkeypatch):
    """指纹必须真的是渲染内容的 sha256 前缀，且能区分版本；模型名不能为空。

    只记版本号抓不到「正文被改但版本号没动」；只记版本不记模型，换模型后无法归因。
    """
    from app.config import load_config
    from scripts.run_eval import _prompt_identity

    cfg = load_config()
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v4")
    a = _prompt_identity(cfg)
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v5")
    rendered = build_system_prompt()
    b = _prompt_identity(cfg)

    assert a["prompt_version"] == "v4" and b["prompt_version"] == "v5"
    assert len(b["prompt_fingerprint"]) == 8
    assert b["prompt_fingerprint"] == hashlib.sha256(rendered.encode("utf-8")).hexdigest()[:8]
    assert b["prompt_chars"] == len(rendered)
    assert a["prompt_fingerprint"] != b["prompt_fingerprint"]
    assert b["gen_model"]
