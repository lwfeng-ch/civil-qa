# -*- coding: utf-8 -*-
"""供应商预设表与 `api_style` 分派。

背景（2026-11-15）
------------------
页面要让用户「选已配置好的 Google / NVIDIA，或填自己的模型」。预设表是三个消费者的
单一事实源：`GET /api/admin/models` 的目录、`build_driver` 的协议分派、上下文上限校验。
三处各写一份必然漂移——所以这里守的就是「只有一份」。

**最要紧的守卫是反事实**：不选 gemini 时，`build_driver` 的返回类型与参数必须与改动前
一致。否则「新增可选能力」就变成了「静默改变默认行为」。
"""
from __future__ import annotations

import pytest

from app.config import LLMConfig
from app.loop import providers as P
from app.loop.driver import OpenAIDriver, build_driver


class _Cfg:
    """最小 cfg 替身：只有 build_driver 会读的字段。"""

    def __init__(self, **llm_kw):
        base = dict(
            provider="openai",
            base_url="https://integrate.api.nvidia.com/v1",
            model="nvidia/nemotron-3.5-bolt-e4b",
            api_key="k",
            temperature=0.0,
            top_p=0.95,
            timeout_s=30.0,
            max_tokens=4096,
            max_tokens_cap=8192,
        )
        base.update(llm_kw)
        self.llm = LLMConfig(**base)


# ---------------------------------------------------------------- 反事实核心


def test_default_llm_config_api_style_is_openai() -> None:
    """默认必须是 openai：不得让 gemini 成为默认协议。"""
    assert LLMConfig().api_style == "openai"


def test_build_driver_unchanged_when_openai_style(monkeypatch) -> None:
    """不选 gemini 时走原 OpenAIDriver，且关键参数逐一相同。"""
    monkeypatch.delenv("CIVIL_QA_FC", raising=False)
    cfg = _Cfg()
    drv = build_driver(cfg)
    assert isinstance(drv, OpenAIDriver)
    assert drv.base_url == cfg.llm.base_url
    assert drv.model == cfg.llm.model
    assert drv.api_key == cfg.llm.api_key
    assert drv.temperature == cfg.llm.temperature


def test_missing_api_style_attribute_falls_back_to_openai() -> None:
    """老配置对象没有 api_style 字段时也必须落到 openai（前向兼容）。"""
    class _Old:
        class llm:  # noqa: N801 - 模拟老结构
            provider = "openai"
            base_url = "https://x/v1"
            model = "m"
            api_key = "k"
            temperature = 0.0
            top_p = 0.95
            timeout_s = 10.0
            max_tokens = 100
            max_tokens_cap = 200

    drv = build_driver(_Old())
    assert isinstance(drv, OpenAIDriver)


def test_gemini_style_selects_gemini_driver() -> None:
    """显式选 gemini 才切适配器。"""
    from app.loop.gemini import GeminiDriver

    drv = build_driver(_Cfg(api_style="gemini", base_url="https://generativelanguage.googleapis.com/v1beta"))
    assert isinstance(drv, GeminiDriver)
    assert drv.provider == "google"


def test_fake_provider_still_wins() -> None:
    """fake 优先于 api_style：离线测试不能被 gemini 分支劫持。"""
    drv = build_driver(_Cfg(provider="fake", api_style="gemini"))
    assert not isinstance(drv, OpenAIDriver)


# ---------------------------------------------------------------- 预设表


def test_presets_have_unique_provider_model_pairs() -> None:
    seen = [(p.provider, p.model) for p in P.PRESETS]
    assert len(seen) == len(set(seen)), "预设表里有重复条目"


def test_every_preset_has_valid_style_and_url() -> None:
    for p in P.PRESETS:
        assert p.api_style in ("openai", "gemini"), p.model
        assert p.base_url.startswith("https://"), f"{p.model} 的 base_url 必须 https"
        assert p.context_window_max > 0


def test_chat_presets_excludes_embedding() -> None:
    """对话下拉框不能出现 embedding 模型——换它会要求重建索引。"""
    for p in P.chat_presets():
        assert "embedding" not in p.tags
    names = [p.model for p in P.chat_presets()]
    assert "nvidia/nemotron-3.5-embed-1b" not in names
    # 但它在完整 PRESETS 里（便于说明「不可直接切」）
    assert any(p.model == "nvidia/nemotron-3.5-embed-1b" for p in P.PRESETS)


def test_default_production_model_is_first_chat_preset() -> None:
    """当前生产模型必须在列表里且排第一（默认选中）。"""
    first = P.chat_presets()[0]
    assert first.model == "nvidia/nemotron-3.5-bolt-e4b"


def test_by_model_unknown_returns_none() -> None:
    assert P.by_model("no/such-model") is None
    assert P.by_model("gemini-4-hydrogen") is not None


def test_public_view_has_no_secret_fields() -> None:
    """对前端的公开视图不得含任何凭据字段。"""
    for p in P.PRESETS:
        d = p.to_public()
        for bad in ("api_key", "key", "secret", "token"):
            assert bad not in d


# ---------------------------------------------------------------- 上下文校验


def test_context_cap_known_model() -> None:
    assert P.context_cap_for("nvidia/nemotron-3.5-bolt-e4b") == 128_000
    assert P.context_cap_for("gemini-4-hydrogen") == 1_000_000


def test_context_cap_unknown_model_is_conservative() -> None:
    """未知模型给保守上限，绝不返回「无限」。"""
    cap = P.context_cap_for("custom/unknown-model")
    assert isinstance(cap, int) and 0 < cap <= 200_000


@pytest.mark.parametrize(
    "cw,model,ok",
    [
        (128_000, "nvidia/nemotron-3.5-bolt-e4b", True),
        (128_001, "nvidia/nemotron-3.5-bolt-e4b", False),
        (500_000, "gemini-4-hydrogen", True),
        (1_000_001, "gemini-4-hydrogen", False),
        (0, "gemini-4-hydrogen", False),
        (-1, "gemini-4-hydrogen", False),
    ],
)
def test_validate_context_window(cw: int, model: str, ok: bool) -> None:
    err = P.validate_context_window(cw, model)
    assert (err is None) is ok, err


def test_validate_context_window_rejects_non_integer() -> None:
    assert P.validate_context_window("abc", "gemini-4-hydrogen") is not None
