import json
from typing import Any

import httpx
import pytest

from evalsentry.errors import ModelError
from evalsentry.llm import ChatRequest, Message, OpenAICompatibleClient, Usage

REQUEST = ChatRequest(
    model="gpt-test",
    messages=(Message("system", "be terse"), Message("user", "hi")),
    seed=7,
    json_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
)


def _completion(content: str = '{"ok": true}', **usage: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "gpt-test-2026",
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": usage,
        },
    )


class Recorder:
    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def client(self, **kwargs: Any) -> OpenAICompatibleClient:
        return OpenAICompatibleClient(
            transport=httpx.MockTransport(self.handler), sleep=self.sleep, **kwargs
        )


async def test_sends_openai_payload_and_parses_content_and_usage() -> None:
    recorder = Recorder(
        _completion(
            prompt_tokens=120, completion_tokens=8, prompt_tokens_details={"cached_tokens": 100}
        )
    )
    client = recorder.client(base_url="https://llm.local/v1/", api_key="sk-x")

    response = await client.complete(REQUEST)

    sent = recorder.requests[0]
    assert str(sent.url) == "https://llm.local/v1/chat/completions"
    assert sent.headers["Authorization"] == "Bearer sk-x"
    body = json.loads(sent.content)
    assert body["messages"] == [
        {"role": "system", "content": "be terse"},
        {"role": "user", "content": "hi"},
    ]
    assert body["seed"] == 7
    assert body["temperature"] == 0.0
    assert body["response_format"]["json_schema"]["strict"] is True
    assert response.content == '{"ok": true}'
    assert response.model == "gpt-test-2026"
    assert response.usage == Usage(input_tokens=120, output_tokens=8, cached_input_tokens=100)
    assert not response.from_cache
    await client.aclose()


async def test_custom_headers_take_precedence_for_azure_style_auth() -> None:
    recorder = Recorder(_completion())
    client = recorder.client(api_key=None, headers={"api-key": "azure-key"})

    await client.complete(REQUEST)

    assert recorder.requests[0].headers["api-key"] == "azure-key"
    assert "Authorization" not in recorder.requests[0].headers


async def test_retries_rate_limits_honouring_retry_after() -> None:
    recorder = Recorder(
        httpx.Response(429, headers={"retry-after": "2"}),
        httpx.Response(503),
        _completion(),
    )

    response = await recorder.client(max_retries=3).complete(REQUEST)

    assert response.content == '{"ok": true}'
    assert len(recorder.requests) == 3
    assert recorder.sleeps[0] == 2.0


async def test_gives_up_after_max_retries() -> None:
    request = httpx.Request("POST", "https://x")
    recorder = Recorder(*(httpx.ConnectError("refused", request=request) for _ in range(3)))

    with pytest.raises(ModelError, match="failed: refused"):
        await recorder.client(max_retries=2).complete(REQUEST)
    assert len(recorder.requests) == 3


async def test_client_errors_are_not_retried() -> None:
    recorder = Recorder(httpx.Response(400, text="bad schema"))

    with pytest.raises(ModelError, match="HTTP 400: bad schema"):
        await recorder.client().complete(REQUEST)
    assert len(recorder.requests) == 1


async def test_unexpected_body_raises_model_error() -> None:
    recorder = Recorder(httpx.Response(200, json={"error": "nope"}))

    with pytest.raises(ModelError, match="unexpected response format"):
        await recorder.client().complete(REQUEST)


def test_request_fingerprint_changes_with_any_field() -> None:
    same = ChatRequest(
        model=REQUEST.model, messages=REQUEST.messages, seed=7, json_schema=REQUEST.json_schema
    )
    other = ChatRequest(
        model=REQUEST.model, messages=REQUEST.messages, seed=8, json_schema=REQUEST.json_schema
    )

    assert REQUEST.fingerprint() == same.fingerprint()
    assert REQUEST.fingerprint() != other.fingerprint()
