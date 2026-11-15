"""`CIVIL_QA_API_STYLE` 入口的守卫（Google 通道能否真正被选中）。

背景（2026-11-15 实测）
----------------------
`build_driver` 的分派条件是 `cfg.llm.api_style == "gemini"`（driver.py:391），而
`CIVIL_QA_PROVIDER` 映射的是 `llm.provider`（config.py:438）——两个不同字段。
结果是 `CIVIL_QA_PROVIDER=gemini` 实测仍返回 `OpenAIDriver`，**Gemini 通道事实上
无法通过任何环境变量选中**。本文件守的就是这条通路真的通了，且默认行为不变。

最要紧的四条：

1. **反事实**：未设 `CIVIL_QA_API_STYLE` 时，装配结果与改动前逐位一致；
2. **端点与模型必须跟着风格走**：`.env` 里本来就写着 NVIDIA 的 base_url/model，
   若按「环境变量是否为空」判断「是否显式指定」，就会把请求打到
   `https://integrate.api.nvidia.com/v1/interactions`（404）——这是实测踩到的真 bug；
3. **密钥按风格回落**：显式 `CIVIL_QA_API_KEY` 优先，其次 `GEMINI_API_KEY`；
   不回落就会把 NVIDIA 的 key 发给 Google（必然 401，症状像远端故障）；
4. **测试自身必须把 provider 从 fake 摘出来**：`conftest.py` 把
   `CIVIL_QA_PROVIDER` setdefault 成 `fake`，而 `build_driver` 里 `provider == "fake"`
   优先于 `api_style` 分派（driver.py:386 在 :391 之前 return）。不覆盖的话本文件
   永远只能拿到 `FakeDriver`，测不到任何协议分派——这曾让 3 条用例假红。
"""
from __future__ import annotations

import pytest

from app import config as C
from app.loop import providers as P
from app.loop.driver import OpenAIDriver, build_driver

NVIDIA_BASE = "https://integrate.api.nvidia.com/v1"
NVIDIA_MODEL = "nvidia/nemotron-3.5-bolt-e4b"
GEMINI_KEY = "g-key-for-test"


def _load(
    monkeypatch,
    *,
    style: str | None = None,
    base_url: str = NVIDIA_BASE,
    model: str = NVIDIA_MODEL,
    api_key: str | None = None,
    gemini_key: str | None = None,
):
    """按给定环境加载配置。

    全部走 `monkeypatch.setenv`（而非 delenv），两个原因：
      - `.env` 会在 `load_config()` 里被重新注入，`delenv` 之后反而拿到文件里的值，
        造成用例之间互相污染；
      - 显式给值才能准确表达「这就是本次用例的输入」。
    """
    # conftest 把 provider 固定成 fake，而 fake 优先于 api_style 分派——必须覆盖。
    monkeypatch.setenv("CIVIL_QA_PROVIDER", "openai")
    if style is None:
        monkeypatch.delenv("CIVIL_QA_API_STYLE", raising=False)
    else:
        monkeypatch.setenv("CIVIL_QA_API_STYLE", style)
    monkeypatch.setenv("CIVIL_QA_BASE_URL", base_url)
    monkeypatch.setenv("CIVIL_QA_MODEL", model)
    if api_key is None:
        monkeypatch.delenv("CIVIL_QA_API_KEY", raising=False)
    else:
        monkeypatch.setenv("CIVIL_QA_API_KEY", api_key)
    if gemini_key is None:
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    else:
        monkeypatch.setenv("GEMINI_API_KEY", gemini_key)
    return C.load_config()


# ---------------------------------------------------------------- 反事实核心


def test_unset_style_keeps_openai_and_original_endpoint(monkeypatch) -> None:
    """未设 `CIVIL_QA_API_STYLE`：驱动类、端点、模型都必须与改动前一致。"""
    cfg = _load(monkeypatch)
    assert cfg.llm.api_style == "openai"
    assert cfg.llm.base_url == NVIDIA_BASE
    assert cfg.llm.model == NVIDIA_MODEL
    assert isinstance(build_driver(cfg), OpenAIDriver)


def test_empty_style_is_still_openai(monkeypatch) -> None:
    """空字符串等价于未设——不能因为读到空串就当成非法值抛错。"""
    cfg = _load(monkeypatch, style="")
    assert cfg.llm.api_style == "openai"
    assert isinstance(build_driver(cfg), OpenAIDriver)


# ---------------------------------------------------------------- gemini 通路


def test_style_env_selects_gemini_driver(monkeypatch) -> None:
    """设 `CIVIL_QA_API_STYLE=gemini` 必须真的装配出 GeminiDriver。"""
    from app.loop.gemini import GeminiDriver

    cfg = _load(monkeypatch, style="gemini", gemini_key=GEMINI_KEY)
    assert cfg.llm.api_style == "gemini"
    assert isinstance(build_driver(cfg), GeminiDriver)


def test_gemini_style_overrides_other_provider_endpoint(monkeypatch) -> None:
    """**实测踩到的回归**：`.env` 里有 NVIDIA 的 base_url/model。

    选了 gemini 之后，端点与模型必须被换成 Google 的；否则 `gemini.py` 拼出的
    `f"{base_url}/interactions"` 会指向 NVIDIA 的 /v1 前缀（404），模型名 Google 也不认。
    这条用例若变红，说明「用谷歌」又会退回到静默失效。
    """
    cfg = _load(monkeypatch, style="gemini")
    assert "generativelanguage.googleapis.com" in cfg.llm.base_url
    assert cfg.llm.base_url == C.GEMINI_DEFAULT_BASE_URL
    assert cfg.llm.model.startswith("gemini")
    assert cfg.llm.model == C.GEMINI_DEFAULT_MODEL


def test_explicit_google_endpoint_is_respected(monkeypatch) -> None:
    """用户显式指定 Google 端点/模型时不得被默认值覆盖。"""
    custom = "https://generativelanguage.googleapis.com/v1beta-openai"
    cfg = _load(
        monkeypatch,
        style="gemini",
        base_url=custom,
        model="gemini-3.5-flash",
    )
    assert cfg.llm.base_url == custom
    assert cfg.llm.model == "gemini-3.5-flash"


# ---------------------------------------------------------------- 密钥回落


def test_gemini_falls_back_to_gemini_api_key(monkeypatch) -> None:
    """未设 `CIVIL_QA_API_KEY` 时必须回落 `GEMINI_API_KEY`，而不是沿用 NVIDIA 的 key。"""
    cfg = _load(monkeypatch, style="gemini", gemini_key=GEMINI_KEY)
    assert cfg.llm.api_key == GEMINI_KEY


def test_explicit_api_key_wins_over_gemini_key(monkeypatch) -> None:
    """显式 `CIVIL_QA_API_KEY` 优先于 `GEMINI_API_KEY`。"""
    cfg = _load(
        monkeypatch, style="gemini", gemini_key=GEMINI_KEY, api_key="explicit-key"
    )
    assert cfg.llm.api_key == "explicit-key"


# ---------------------------------------------------------------- 非法值


def test_unknown_style_raises(monkeypatch) -> None:
    """未知风格必须显式报错，不能静默落回 openai（否则又是一次静默失效）。"""
    with pytest.raises(C.ConfigError):
        _load(monkeypatch, style="grok")


# ---------------------------------------------------------------- 不漂移


def test_module_defaults_do_not_drift_from_preset_table(monkeypatch) -> None:
    """`config` 里的 Google 默认值必须与预设表同源，否则两处各写一份必然漂移。"""
    assert C.GEMINI_DEFAULT_BASE_URL == P.GOOGLE_BASE
    assert P.by_model(C.GEMINI_DEFAULT_MODEL) is not None
    assert P.by_model(C.GEMINI_DEFAULT_MODEL).api_style == "gemini"


def test_gemini_default_model_is_a_free_tier_usable_preset(monkeypatch) -> None:
    """默认模型必须在预设表里且不是 embedding（换 embedding 要求重建索引）。"""
    m = P.by_model(C.GEMINI_DEFAULT_MODEL)
    assert "embedding" not in m.tags
