"""Client for OpenAI-compatible chat completion APIs.

Works with OpenAI and any server exposing ``POST {base_url}/chat/completions``
in the same format (Azure OpenAI v1, Groq, Gemini's compatibility endpoint,
Ollama, vLLM, ...).
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

from evalsentry.errors import ModelError
from evalsentry.llm.base import ChatRequest, ChatResponse, Usage

DEFAULT_BASE_URL = "https://api.openai.com/v1"
RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})
_MAX_BACKOFF_S = 30.0
_ERROR_BODY_PREVIEW_CHARS = 300

Sleep = Callable[[float], Awaitable[None]]


class OpenAICompatibleClient:
    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str | None = None,
        headers: Mapping[str, str] | None = None,
        timeout_s: float = 60.0,
        max_retries: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        all_headers = dict(headers or {})
        if api_key:
            all_headers.setdefault("Authorization", f"Bearer {api_key}")
        self._client = httpx.AsyncClient(
            headers=all_headers, timeout=timeout_s, transport=transport
        )
        self._max_retries = max_retries
        self._sleep = sleep

    @property
    def endpoint(self) -> str:
        return self._base_url

    async def complete(self, request: ChatRequest) -> ChatResponse:
        payload = _build_payload(request)
        url = f"{self._base_url}/chat/completions"

        for attempt in range(self._max_retries + 1):
            is_last = attempt == self._max_retries
            try:
                response = await self._client.post(url, json=payload)
            except httpx.TransportError as exc:
                if is_last:
                    raise ModelError(f"request to {url} failed: {exc}") from exc
                await self._sleep(_backoff(attempt))
                continue

            if response.status_code in RETRYABLE_STATUS and not is_last:
                await self._sleep(_retry_after(response) or _backoff(attempt))
                continue
            if response.is_error:
                preview = response.text[:_ERROR_BODY_PREVIEW_CHARS]
                raise ModelError(f"{url} returned HTTP {response.status_code}: {preview}")
            return _parse_response(response, request.model)

        raise AssertionError("unreachable: the last attempt always returns or raises")

    async def aclose(self) -> None:
        await self._client.aclose()


def _build_payload(request: ChatRequest) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": request.model,
        "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        "temperature": request.temperature,
    }
    if request.max_tokens is not None:
        payload["max_tokens"] = request.max_tokens
    if request.seed is not None:
        payload["seed"] = request.seed
    if request.json_schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "response", "schema": request.json_schema, "strict": True},
        }
    return payload


def _parse_response(response: httpx.Response, requested_model: str) -> ChatResponse:
    try:
        body = response.json()
        content = body["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ModelError(f"unexpected response format: {response.text[:200]}") from exc
    if not isinstance(content, str):
        raise ModelError("model returned no text content")

    usage = body.get("usage") or {}
    details = usage.get("prompt_tokens_details") or {}
    return ChatResponse(
        content=content,
        model=body.get("model", requested_model),
        usage=Usage(
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
            cached_input_tokens=details.get("cached_tokens", 0),
        ),
    )


def _backoff(attempt: int) -> float:
    # Exponential backoff with full jitter, so concurrent tests don't retry in lockstep.
    return random.uniform(0, min(_MAX_BACKOFF_S, 0.5 * 2**attempt))


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return min(float(response.headers["retry-after"]), _MAX_BACKOFF_S)
    except (KeyError, ValueError):
        return None
