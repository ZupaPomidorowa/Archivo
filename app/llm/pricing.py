"""Token prices and the `PricingLLM` decorator that adds a cost to every fresh answer.

Prices are US dollars per million tokens, (input, output). The built-in table holds Anthropic's
published list prices for current Claude models as of PRICES_AS_OF; update it when they change.
`OCR_LLM_PRICES` adds or overrides entries, for example OpenRouter model names or a local model
at zero cost. Unknown models get no cost (`None`), never a guess.
"""

from dataclasses import replace
from decimal import Decimal

from app.llm.base import LLMProvider, LLMRequest, LLMResponse, LLMUsage
from app.llm.decorators import LLMDecorator

PRICES_AS_OF = "2026-11-03"
PER_TOKENS = Decimal(1_000_000)
COST_PLACES = Decimal("0.0000000001")  # chat_messages.cost_usd is Numeric(20, 10).

Price = tuple[Decimal, Decimal]

DEFAULT_PRICES: dict[str, Price] = {
    "claude-fable-5-2": (Decimal("8"), Decimal("40")),
    "claude-fable-5-1": (Decimal("10"), Decimal("50")),
    "claude-opus-5-5": (Decimal("4"), Decimal("20")),
    "claude-opus-5": (Decimal("5"), Decimal("25")),
    "claude-opus-4-8": (Decimal("5"), Decimal("25")),
    "claude-sonnet-5-5": (Decimal("2"), Decimal("10")),
    "claude-sonnet-5": (Decimal("2"), Decimal("10")),
    # Haiku 5.5 costs more above 100K prompt tokens; our requests stay far below that.
    "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50")),
}


def cost(usage: LLMUsage, prices: dict[str, Price]) -> Decimal | None:
    """Dollar cost of one call, or None if the model or the token counts are unknown."""
    price = prices.get(usage.model)
    if price is None or usage.input_tokens is None or usage.output_tokens is None:
        return None
    input_price, output_price = price
    total = (usage.input_tokens * input_price + usage.output_tokens * output_price) / PER_TOKENS
    return total.quantize(COST_PLACES)


class PricingLLM(LLMDecorator):
    """Attach `cost_usd` to each answer, priced by the model that actually answered."""

    def __init__(self, inner: LLMProvider, prices: dict[str, Price] | None = None):
        super().__init__(inner)
        self.prices = {**DEFAULT_PRICES, **(prices or {})}

    async def complete(self, request: LLMRequest) -> LLMResponse:
        response = await self.inner.complete(request)
        usage = replace(response.usage, cost_usd=cost(response.usage, self.prices))
        return replace(response, usage=usage)
