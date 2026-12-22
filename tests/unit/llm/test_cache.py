from collections.abc import Iterator
from pathlib import Path

import pytest

from evalsentry.llm import ChatRequest, ChatResponse, Message, Usage
from evalsentry.llm.cache import CachedChatModel, CacheMode, ResponseCache


class CountingModel:
    def __init__(self, endpoint: str = "https://a/v1") -> None:
        self.endpoint = endpoint
        self.calls = 0

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.calls += 1
        return ChatResponse(
            content=f"answer {self.calls}", model=request.model, usage=Usage(10, 2, 0)
        )

    async def aclose(self) -> None:
        return None


def _request(text: str = "hi", temperature: float = 0.0) -> ChatRequest:
    return ChatRequest(model="m", messages=(Message("user", text),), temperature=temperature)


@pytest.fixture
def cache(tmp_path: Path) -> Iterator[ResponseCache]:
    with ResponseCache(tmp_path / "cache.db") as response_cache:
        yield response_cache


async def test_identical_requests_are_served_from_cache(cache: ResponseCache) -> None:
    inner = CountingModel()
    model = CachedChatModel(inner, cache)

    first = await model.complete(_request())
    second = await model.complete(_request())
    different = await model.complete(_request("other"))

    assert inner.calls == 2
    assert (first.content, first.from_cache) == ("answer 1", False)
    assert (second.content, second.from_cache) == ("answer 1", True)
    assert second.usage == Usage(10, 2, 0)
    assert different.content == "answer 2"


async def test_cache_persists_across_instances(tmp_path: Path) -> None:
    with ResponseCache(tmp_path / "c.db") as cache:
        await CachedChatModel(CountingModel(), cache).complete(_request())

    inner = CountingModel()
    with ResponseCache(tmp_path / "c.db") as cache:
        response = await CachedChatModel(inner, cache).complete(_request())

    assert inner.calls == 0
    assert response.from_cache


async def test_same_request_to_different_endpoints_is_not_shared(cache: ResponseCache) -> None:
    await CachedChatModel(CountingModel("https://a/v1"), cache).complete(_request())
    other = CountingModel("https://b/v1")

    await CachedChatModel(other, cache).complete(_request())

    assert other.calls == 1


async def test_refresh_mode_calls_model_and_overwrites(cache: ResponseCache) -> None:
    inner = CountingModel()
    await CachedChatModel(inner, cache).complete(_request())

    refreshed = await CachedChatModel(inner, cache, CacheMode.REFRESH).complete(_request())
    reused = await CachedChatModel(inner, cache).complete(_request())

    assert refreshed.content == "answer 2"
    assert reused.content == "answer 2"
    assert reused.from_cache


@pytest.mark.parametrize(("mode", "temperature"), [(CacheMode.OFF, 0.0), (CacheMode.USE, 0.7)])
async def test_off_mode_and_sampled_requests_bypass_cache(
    cache: ResponseCache, mode: CacheMode, temperature: float
) -> None:
    inner = CountingModel()
    model = CachedChatModel(inner, cache, mode)

    await model.complete(_request(temperature=temperature))
    response = await model.complete(_request(temperature=temperature))

    assert inner.calls == 2
    assert not response.from_cache
