"""PROMPT v5 的契约：只加「逐要素回应」约束，不动既有规则。

为什么需要这层保护
------------------
v5 的实现方式是 `PROMPT_V4.replace(...)` —— **字符串替换**。
这种写法有两个必须钉死的性质：

1. **替换必须真的命中了**：若 v4 的锚点文字（`## 六、拒答与范围`）被后人改掉，
   `str.replace` 会**静默返回原文**（不报错），v5 就退化成 v4，
   而评测看到「v5 没提升」会得出完全错误的归因。
   这是本项目反复出现的「沉默失效」形态：不报错，只是行为没生效。

2. **v1–v4 必须保持原样**：论文里 v3/v4 的历史 24 题结果要能复现，
   改 v4 会让那些数字失去依据。

3. **版本可切换**：`CIVIL_QA_PROMPT=v1|v2|v3|v4|v5` 必须全部可用，
   且未注册的版本要有明确报错而不是静默回退。
"""
from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.loop.protocol import (  # noqa: E402
    PROMPT_V1,
    PROMPT_V2,
    PROMPT_V3,
    PROMPT_V4,
    PROMPT_V5,
    PROMPTS,
    build_system_prompt,
)


# ------------------------------------------------------------ 替换是否命中


def test_v5_actually_contains_the_new_clause():
    """替换必须真的生效：v5 里要能找到逐要素约束的关键措辞。"""
    assert "逐条回应" in PROMPT_V5
    assert "事实要素" in PROMPT_V5
    # 不能只是长度变了，内容必须真的多出来
    assert len(PROMPT_V5) > len(PROMPT_V4)


def test_v5_is_not_silently_equal_to_v4():
    """`str.replace` 锚点失效时会静默返回原文——这条防的就是那个沉默失效。

    若后人改了 `## 六、拒答与范围` 这个标题，replace 不再命中，
    v5 就退化成 v4 而没有任何报错。此处直接断言不等。
    """
    assert PROMPT_V5 != PROMPT_V4, "v5 与 v4 完全相同：替换锚点已失效（静默退化）"


def test_v5_clause_is_inserted_at_expected_place():
    """新约束要插在「五、答案结构」之后、「六、拒答与范围」之前。"""
    i_clause = PROMPT_V5.find("逐条回应")
    i_six = PROMPT_V5.find("## 六、拒答与范围")
    i_five = PROMPT_V5.find("## 五、答案结构")
    assert i_five < i_clause < i_six, "新增条款位置不对：应在五之后、六之前"


# ------------------------------------------------- v1–v4 必须保持原样


def test_v1_to_v4_are_untouched():
    """历史版本内容必须与原始定义一致，保证 v3/v4 的历史跑批可复现。"""
    for name, prompt in (("v1", PROMPT_V1), ("v2", PROMPT_V2), ("v3", PROMPT_V3), ("v4", PROMPT_V4)):
        assert "逐条回应题目中的每个事实要素" not in prompt, (
            f"{name} 被加入了 v5 的新约束——历史版本的跑批结果将无法复现"
        )


def test_v5_preserves_v4_hard_rules():
    """v5 只能在 v4 基础上追加，不能丢掉 v4 已调好的硬规则。"""
    must_keep = [
        "一条答案最多引 6 条",       # 引用数量上限
        "不得虚构条号",              # 反幻觉
        "拒答的唯一条件",            # 拒答口径
        "不出现系统内部话语",        # meta_speech
        "先定权利性质",              # 法律分析方法
    ]
    for rule in must_keep:
        assert rule in PROMPT_V5, f"v5 丢掉了 v4 的既有规则：{rule}"


def test_v5_clause_does_not_raise_citation_limit():
    """新条款必须明确「不增加引用数量」，否则会与 max_refs 门控冲突。"""
    assert "不增加引用数量" in PROMPT_V5 or "不得增加引用数量" in PROMPT_V5


# ---------------------------------------------------------- 版本切换


def test_all_versions_registered():
    """全部版本都要能在 PROMPTS 里取到，缺失会导致 build_system_prompt 静默回退。"""
    for v in ("v1", "v2", "v3", "v4", "v5"):
        assert v in PROMPTS, f"{v} 未注册"
        assert isinstance(PROMPTS[v], str) and len(PROMPTS[v]) > 500


def test_build_system_prompt_respects_version(monkeypatch):
    """`CIVIL_QA_PROMPT` 必须真的切换版本内容，而不是只改一个变量。"""
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v5")
    p5 = build_system_prompt()
    assert "逐条回应" in p5

    monkeypatch.setenv("CIVIL_QA_PROMPT", "v4")
    p4 = build_system_prompt()
    assert "逐条回应" not in p4

    # v3 也要可切换
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v3")
    p3 = build_system_prompt()
    assert p3 != p4


def test_default_version_is_v4_when_env_absent(monkeypatch):
    """默认版本保持 **v4**（lead 的决定：不动历史，v5 需显式启用）。

    这一点很关键：默认值若悄悄改成 v5，所有历史跑批都不可复现，
    而且「v5 是否有效」的实验会失去对照。
    """
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    p = build_system_prompt()
    assert "逐条回应" not in p, "未设 CIVIL_QA_PROMPT 时不该默认启用 v5"
    # 渲染会把 `{{TOOLS}}` 换成真实工具列表，所以不能用「等于某个 PROMPTS 原文」来判断，
    # 只断言它确实是 v4 的渲染结果
    assert "协议 v4" in p


def test_unknown_version_falls_back_or_errors_loudly(monkeypatch):
    """未知版本不能静默给出空提示词——那会让模型完全失去约束。"""
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v99")
    p = build_system_prompt()
    # 允许回退到默认，但必须是非空、含协议要素的内容
    assert len(p) > 500
    assert "输出协议" in p or "submit_plan" in p


# ---------------------------------------------------------- 渲染完整性


def test_tools_block_placeholder_is_substituted():
    """`{{TOOLS}}` 必须被真实工具列表替换，否则模型看不到可用工具名。"""
    p = build_system_prompt()
    assert "{{TOOLS}}" not in p
    for tool in ("submit_plan", "search_knowledge", "submit_answer"):
        assert tool in p, f"工具 {tool} 没出现在提示词里"


def test_v5_rendering_is_stable_across_calls():
    """同一版本的渲染结果必须幂等，否则多轮会话里提示词会漂移。"""
    a = build_system_prompt()
    b = build_system_prompt()
    assert a == b


# --------------------------- 代码状态自证（版本 + 指纹 + 模型 三件套）


def test_prompt_identity_records_fingerprint_and_model(monkeypatch):
    """自证必须同时给「版本号 + 指纹 + 模型」，缺一不可。

    只记版本号抓不到「PROMPT 正文被改但版本号没动」；
    只记版本不记模型，换模型后无法归因。
    这两个漏洞都属于「不报错、只是验的不是想验的东西」。
    """
    import hashlib

    from scripts.run_eval import _prompt_identity
    from app.config import load_config

    monkeypatch.setenv("CIVIL_QA_PROMPT", "v5")
    ident = _prompt_identity(load_config())
    assert ident["prompt_version"] == "v5"
    assert len(ident["prompt_fingerprint"]) == 8
    assert ident["prompt_chars"] == len(build_system_prompt())
    # 指纹必须真的是渲染内容的 sha256 前缀
    expect = hashlib.sha256(build_system_prompt().encode("utf-8")).hexdigest()[:8]
    assert ident["prompt_fingerprint"] == expect
    assert ident["gen_model"]  # 模型名不能为空


def test_prompt_identity_differs_between_versions(monkeypatch):
    """v4 与 v5 的指纹必须不同——否则指纹就失去了「区分代码状态」的作用。"""
    from scripts.run_eval import _prompt_identity
    from app.config import load_config

    cfg = load_config()
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v4")
    a = _prompt_identity(cfg)
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v5")
    b = _prompt_identity(cfg)
    assert a["prompt_version"] != b["prompt_version"]
    assert a["prompt_fingerprint"] != b["prompt_fingerprint"]
    assert a["prompt_chars"] != b["prompt_chars"]


def test_default_version_is_v4_not_v5(monkeypatch):
    """默认必须是 v4 —— 这是实测踩过的坑。

    `PROMPT_VERSION = os.getenv("CIVIL_QA_PROMPT", "v4")`，
    有人以为「不设环境变量就是 v5」，结果验的是 v4，
    把「反馈层修复无效」当成结论，实际是 prompt 版本用错。
    """
    from scripts.run_eval import _prompt_identity
    from app.config import load_config

    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    ident = _prompt_identity(load_config())
    assert ident["prompt_version"] == "v4"
