"""API runtime configuration constants."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final


@dataclass(frozen=True, slots=True)
class ModelTokenCostUsdPer1M:
    """LLM token price in USD per one million tokens."""

    input_usd: Decimal
    output_usd: Decimal


# 成本监控只需要稳定的模型单价配置，不应把价格写进
# domain/contract（领域层/契约模型层）。
# 单价统一使用 USD / 1M tokens，telemetry helper 再按实际 token 数换算。
# 价格来源按 2026-04-17 公开 vendor pricing 记录：Claude 见
# https://platform.claude.com/docs/en/about-claude/pricing，Gemini 见
# https://cloud.google.com/vertex-ai/generative-ai/pricing；后续调价只改本配置。
MODEL_TOKEN_COST_USD_PER_1M: Final[dict[str, ModelTokenCostUsdPer1M]] = {
    "gemini-3-flash": ModelTokenCostUsdPer1M(
        input_usd=Decimal("0.50"),
        output_usd=Decimal("3.00"),
    ),
    "claude-haiku-4-5": ModelTokenCostUsdPer1M(
        input_usd=Decimal("1.00"),
        output_usd=Decimal("5.00"),
    ),
    "claude-opus-4-6": ModelTokenCostUsdPer1M(
        input_usd=Decimal("5.00"),
        output_usd=Decimal("25.00"),
    ),
    "claude-opus-4.6": ModelTokenCostUsdPer1M(
        input_usd=Decimal("5.00"),
        output_usd=Decimal("25.00"),
    ),
}
FALLBACK_MODEL_TOKEN_COST_USD_PER_1M: Final[ModelTokenCostUsdPer1M] = (
    ModelTokenCostUsdPer1M(
        input_usd=Decimal("1.00"),
        output_usd=Decimal("5.00"),
    )
)
TOKEN_COST_QUANT: Final[Decimal] = Decimal("0.0000000001")
