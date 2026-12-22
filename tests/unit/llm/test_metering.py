import pytest

from evalsentry.errors import ConfigError
from evalsentry.llm import ChatRequest, ChatResponse, Message, Usage
from evalsentry.llm.metering import (
    BUILTIN_PRICING,
    BudgetExceededError,
    CostMeter,
    MeteredChatModel,
    Pricing,
    lookup_pricing,
)

REQUEST = ChatRequest(model="m", messages=(Message("user", "hi"),))
PRICING = Pricing(input_per_mtok=1.0, output_per_mtok=4.0, cached_input_per_mtok=0.25)


class FakeModel:
    endpoint = "fake://"

    def __init__(self, *, from_cache: bool = False) -> None:
        self.calls = 0
        self.from_cache = from_cache

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.calls += 1
        usage = Usage(input_tokens=1_000_000, output_tokens=500_000, cached_input_tokens=400_000)
        return ChatResponse(
            content="ok", model=request.model, usage=usage, from_cache=self.from_cache
        )

    async def aclose(self) -> None:
        return None


def test_cost_bills_cached_input_tokens_at_discounted_rate() -> None:
    usage = Usage(input_tokens=1_000_000, output_tokens=500_000, cached_input_tokens=400_000)

    # 600k uncached * $1 + 400k cached * $0.25 + 500k output * $4 (per million)
    assert PRICING.cost(usage) == pytest.approx(0.6 + 0.1 + 2.0)


def test_cached_rate_defaults_to_full_input_price() -> None:
    usage = Usage(input_tokens=1_000_000, cached_input_tokens=1_000_000)

    assert Pricing(1.0, 4.0).cost(usage) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gpt-4o-mini", "gpt-4o-mini"),
        ("gpt-4o-mini-2024-07-18", "gpt-4o-mini"),
        ("gpt-4o-2024-08-06", "gpt-4o"),
        ("llama-3.1-8b", None),
    ],
)
def test_lookup_pricing_matches_dated_snapshots(model: str, expected: str | None) -> None:
    assert lookup_pricing(model) == (BUILTIN_PRICING[expected] if expected else None)


async def test_meter_accumulates_usage_and_cost() -> None:
    meter = CostMeter()
    model = MeteredChatModel(FakeModel(), meter, PRICING)

    await model.complete(REQUEST)
    await model.complete(REQUEST)

    summary = meter.summary
    assert summary.calls == 2
    assert summary.cache_hits == 0
    assert summary.usage.input_tokens == 2_000_000
    assert summary.cost_usd == pytest.approx(2 * 2.7)


async def test_cache_hits_are_counted_but_free() -> None:
    meter = CostMeter()

    await MeteredChatModel(FakeModel(from_cache=True), meter, PRICING).complete(REQUEST)

    assert (meter.summary.calls, meter.summary.cache_hits, meter.summary.cost_usd) == (1, 1, 0.0)
    assert meter.summary.usage == Usage()


async def test_unpriced_calls_are_counted_separately() -> None:
    meter = CostMeter()

    await MeteredChatModel(FakeModel(), meter, pricing=None).complete(REQUEST)

    assert meter.summary.unpriced_calls == 1
    assert meter.summary.cost_usd == 0.0


async def test_budget_blocks_calls_once_reached() -> None:
    inner = FakeModel()
    model = MeteredChatModel(inner, CostMeter(max_cost_usd=5.0), PRICING)

    await model.complete(REQUEST)  # $2.70
    await model.complete(REQUEST)  # $5.40, crosses the budget
    with pytest.raises(BudgetExceededError, match=r"budget of \$5.00 reached"):
        await model.complete(REQUEST)
    assert inner.calls == 2


def test_budget_without_pricing_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="needs known model pricing"):
        MeteredChatModel(FakeModel(), CostMeter(max_cost_usd=1.0), pricing=None)
