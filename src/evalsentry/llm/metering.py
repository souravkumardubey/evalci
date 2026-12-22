"""Token pricing and cost metering for model calls."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from evalsentry.errors import ConfigError, ModelError
from evalsentry.llm.base import ChatModel, ChatRequest, ChatResponse, Usage

_PER_MILLION = 1_000_000


class BudgetExceededError(ModelError):
    """The run's model spend reached the configured ``--max-cost``."""


@dataclass(frozen=True, slots=True)
class Pricing:
    """USD per million tokens."""

    input_per_mtok: float
    output_per_mtok: float
    # Price for input tokens served from the provider's prompt cache; defaults to full price.
    cached_input_per_mtok: float | None = None

    def cost(self, usage: Usage) -> float:
        cached_rate = (
            self.input_per_mtok
            if self.cached_input_per_mtok is None
            else self.cached_input_per_mtok
        )
        uncached_input = usage.input_tokens - usage.cached_input_tokens
        return (
            uncached_input * self.input_per_mtok
            + usage.cached_input_tokens * cached_rate
            + usage.output_tokens * self.output_per_mtok
        ) / _PER_MILLION


# Published list prices at the time of writing; override per suite with `judge.pricing`.
BUILTIN_PRICING: dict[str, Pricing] = {
    "gpt-4o-mini": Pricing(0.15, 0.60, 0.075),
    "gpt-4o": Pricing(2.50, 10.00, 1.25),
    "gpt-4.1-nano": Pricing(0.10, 0.40, 0.025),
    "gpt-4.1-mini": Pricing(0.40, 1.60, 0.10),
    "gpt-4.1": Pricing(2.00, 8.00, 0.50),
}


def lookup_pricing(model: str) -> Pricing | None:
    """Find built-in pricing, also matching dated snapshots like ``gpt-4o-mini-2024-07-18``."""
    if model in BUILTIN_PRICING:
        return BUILTIN_PRICING[model]
    prefixes = [name for name in BUILTIN_PRICING if model.startswith(f"{name}-")]
    return BUILTIN_PRICING[max(prefixes, key=len)] if prefixes else None


@dataclass(frozen=True, slots=True)
class UsageSummary:
    calls: int = 0
    cache_hits: int = 0
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    # Calls to models without known pricing; their cost is not included in cost_usd.
    unpriced_calls: int = 0


class CostMeter:
    """Accumulates usage and cost for a run and enforces an optional budget.

    The budget is checked before each call, so concurrent in-flight calls can
    overshoot it slightly; it bounds spend rather than capping it exactly.
    """

    def __init__(self, max_cost_usd: float | None = None) -> None:
        self.max_cost_usd = max_cost_usd
        self._summary = UsageSummary()

    @property
    def summary(self) -> UsageSummary:
        return self._summary

    def check_budget(self) -> None:
        if self.max_cost_usd is not None and self._summary.cost_usd >= self.max_cost_usd:
            raise BudgetExceededError(
                f"model budget of ${self.max_cost_usd:.2f} reached "
                f"(spent ${self._summary.cost_usd:.4f})"
            )

    def record(self, response: ChatResponse, pricing: Pricing | None) -> None:
        s = self._summary
        if response.from_cache:
            self._summary = replace(s, calls=s.calls + 1, cache_hits=s.cache_hits + 1)
            return
        self._summary = replace(
            s,
            calls=s.calls + 1,
            usage=s.usage + response.usage,
            cost_usd=s.cost_usd + (pricing.cost(response.usage) if pricing else 0.0),
            unpriced_calls=s.unpriced_calls + (pricing is None),
        )


class MeteredChatModel:
    """Wraps a ChatModel to record usage and cost of every call in a CostMeter."""

    def __init__(self, inner: ChatModel, meter: CostMeter, pricing: Pricing | None) -> None:
        if meter.max_cost_usd is not None and pricing is None:
            raise ConfigError(
                "a cost budget needs known model pricing; set `judge.pricing` for this model"
            )
        self._inner = inner
        self._meter = meter
        self._pricing = pricing

    @property
    def endpoint(self) -> str:
        return self._inner.endpoint

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self._meter.check_budget()
        response = await self._inner.complete(request)
        self._meter.record(response, self._pricing)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()
