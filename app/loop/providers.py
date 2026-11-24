"""模型供应商预设表（单一事实源）。

为什么单独一个模块
------------------
页面要让用户「选已配置好的 Google / NVIDIA，或填自己的模型」。这些预设有三个消费者：

    1. `GET /api/admin/models` 把目录给前端渲染下拉框；
    2. `build_driver` 决定用哪个协议适配器（openai 兼容 / gemini 原生）；
    3. 上下文窗口的上限校验（前端 + 后端双端校验，不能只信前端）。

如果三处各自写一份清单，必然漂移——这正是本项目反复归档的「两套清单并存必然漂移」。
所以这里只写一份，其余全部从这里派生。

实测依据（2026-11-15，curl 真打，见 docs/specs/可调配API-影响评估-2026-11-15.md §1.3）：
  - gemini-4-hydrogen / 3.6-flash / 3.5-flash / 3.5-flash-lite / 3.1-flash-lite  → 200
  - gemini-4-argon / gemini-4-carbon  → 429「limit: 0 input tokens per minute on Free Tier」
  - gemini-2.5-flash / 2.5-pro        → 404「no longer available to new users」
  - gemma-4-26b-a4b-it                → 200
所以免费层可用的主力是 4-hydrogen 与 3.x-flash 系列，与「列表里有」是两回事。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: 上下文窗口的保守上限。`context_window` 是用户可调项，但**不得超过模型能力**。
#: 超出会静默截断或直接 400，因此双端都要校验。
DEFAULT_CONTEXT_CAP = 1_000_000


@dataclass(frozen=True)
class ModelPreset:
    """一个可选的模型条目。"""

    provider: str            # nvidia | google | custom
    model: str
    label: str
    api_style: str           # openai | gemini
    base_url: str
    context_window_max: int
    #: 免费层是否实测可用（None = 未实测）。页面据此显示提示，但不阻止选择——
    #: 用户可能已升级付费层。
    free_tier_ok: bool | None = None
    note: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)

    def to_public(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "label": self.label,
            "api_style": self.api_style,
            "context_window_max": self.context_window_max,
            "free_tier_ok": self.free_tier_ok,
            "note": self.note,
            "tags": list(self.tags),
        }


NVIDIA_BASE = "https://integrate.api.nvidia.com/v1"
GOOGLE_BASE = "https://generativelanguage.googleapis.com/v1beta"

#: 内置预设。第一个是当前生产在用的模型，默认选中它。
PRESETS: tuple[ModelPreset, ...] = (
    # ---------------- NVIDIA（生产在用） ----------------
    ModelPreset(
        provider="nvidia",
        model="nvidia/nemotron-3.5-bolt-e4b",
        label="Nemotron 3.5 Bolt（当前生产）",
        api_style="openai",
        base_url=NVIDIA_BASE,
        context_window_max=128_000,
        free_tier_ok=True,
        note="实测 2.5–4.2s 返回、JSON 合法、中文准确；本系统默认模型",
        tags=("默认", "稳定"),
    ),
    ModelPreset(
        provider="nvidia",
        model="nvidia/nemotron-3.5-embed-1b",
        label="Nemotron 3.5 Embed（向量，勿与对话混用）",
        api_style="openai",
        base_url=NVIDIA_BASE,
        context_window_max=8_192,
        free_tier_ok=True,
        note="这 是 embedding 模型，不属于对话模型；换它会要求重建索引",
        tags=("embedding", "不可直接切"),
    ),
    # ---------------- Google（实测可用） ----------------
    ModelPreset(
        provider="google",
        model="gemini-4-hydrogen",
        label="Gemini 4 Hydrogen",
        api_style="gemini",
        base_url=GOOGLE_BASE,
        context_window_max=1_000_000,
        free_tier_ok=True,
        note="实测 200；结构化输出可直接按 JSON Schema 约束（比 NVIDIA 托管端点更强）",
        tags=("推荐", "强结构化输出"),
    ),
    ModelPreset(
        provider="google",
        model="gemini-3.6-flash",
        label="Gemini 3.6 Flash",
        api_style="gemini",
        base_url=GOOGLE_BASE,
        context_window_max=1_000_000,
        free_tier_ok=True,
        note="实测 200",
        tags=("快",),
    ),
    ModelPreset(
        provider="google",
        model="gemini-3.5-flash",
        label="Gemini 3.5 Flash",
        api_style="gemini",
        base_url=GOOGLE_BASE,
        context_window_max=1_000_000,
        free_tier_ok=True,
        note="实测 200",
        tags=("快",),
    ),
    ModelPreset(
        provider="google",
        model="gemini-3.1-flash-lite",
        label="Gemini 3.1 Flash Lite",
        api_style="gemini",
        base_url=GOOGLE_BASE,
        context_window_max=1_000_000,
        free_tier_ok=True,
        note="实测 200；最省额度",
        tags=("最省",),
    ),
    ModelPreset(
        provider="google",
        model="gemma-4-26b-a4b-it",
        label="Gemma 4 26B",
        api_style="gemini",
        base_url=GOOGLE_BASE,
        context_window_max=128_000,
        free_tier_ok=True,
        note="实测 200",
        tags=("开源权重",),
    ),
    # ---------------- 免费层已知不可用（列出以便解释 429，不隐藏） ----------------
    ModelPreset(
        provider="google",
        model="gemini-4-carbon",
        label="Gemini 4 Carbon（免费层配额 0）",
        api_style="gemini",
        base_url=GOOGLE_BASE,
        context_window_max=1_000_000,
        free_tier_ok=False,
        note="实测 429：Free Tier 每分钟输入 token 限制为 0，需升级付费层",
        tags=("需付费",),
    ),
    ModelPreset(
        provider="google",
        model="gemini-4-argon",
        label="Gemini 4 Argon（免费层配额 0）",
        api_style="gemini",
        base_url=GOOGLE_BASE,
        context_window_max=1_000_000,
        free_tier_ok=False,
        note="实测 429：同 Carbon，免费层不可用",
        tags=("需付费",),
    ),
)

#: 自定义端点的默认上下文上限（未知模型，给一个保守值）
CUSTOM_CONTEXT_CAP = 128_000


def by_model(model: str) -> ModelPreset | None:
    """按模型名查预设。找不到返回 None（视为自定义）。"""
    m = (model or "").strip()
    for p in PRESETS:
        if p.model == m:
            return p
    return None


def chat_presets() -> tuple[ModelPreset, ...]:
    """只要对话模型（排除 embedding）。页面下拉框用这个。"""
    return tuple(p for p in PRESETS if "embedding" not in p.tags)


def context_cap_for(model: str, api_style: str = "openai",
                    base_url: str = "") -> int:
    """该模型的上下文上限。未知模型给保守默认，绝不返回「无限」。"""
    preset = by_model(model)
    if preset is not None:
        return preset.context_window_max
    if api_style == "gemini":
        return 1_000_000
    return CUSTOM_CONTEXT_CAP


def validate_context_window(context_window: int, model: str, *,
                            api_style: str = "openai", base_url: str = "") -> str | None:
    """校验 `context_window` 是否超过该模型上限。合规返回 None，否则返回错误说明。

    **双端校验的理由**：前端校验能被绕过（直接打 PUT），所以后端必须再校验一次。
    这也是本项目「不能只信前端」的一贯做法。
    """
    try:
        cw = int(context_window)
    except (TypeError, ValueError):
        return f"context_window 必须是整数，收到 {context_window!r}"
    if cw <= 0:
        return f"context_window 必须为正数，收到 {cw}"
    cap = context_cap_for(model, api_style=api_style, base_url=base_url)
    if cw > cap:
        return (
            f"context_window={cw} 超过模型 {model} 的上限 {cap}。"
            "超出会导致静默截断或 400，请调低。"
        )
    return None
