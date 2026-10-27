"""成本估算：只做乘法，不做单位猜测。

pricing 为 0 表示不计价，此时 cost 恒为 0，接口返回 priced=false。
"""
from __future__ import annotations

from ..config import PricingConfig


def estimate(tokens_in: int, tokens_out: int, pricing: PricingConfig) -> float:
    return round(
        max(0, tokens_in) * pricing.input_per_1k / 1000.0
        + max(0, tokens_out) * pricing.output_per_1k / 1000.0,
        6,
    )


def priced(pricing: PricingConfig) -> bool:
    return pricing.input_per_1k > 0 or pricing.output_per_1k > 0
