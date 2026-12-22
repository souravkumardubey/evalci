"""Provider-neutral types for chat model calls."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str


@dataclass(frozen=True, slots=True)
class ChatRequest:
    model: str
    messages: tuple[Message, ...]
    temperature: float = 0.0
    max_tokens: int | None = None
    seed: int | None = None
    # When set, the model must reply with JSON matching this schema.
    json_schema: dict[str, Any] | None = None

    def fingerprint(self) -> str:
        """Stable hash of everything that can influence the response."""
        canonical = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    # Input tokens the provider served from its own prompt cache (billed at a discount).
    cached_input_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cached_input_tokens=self.cached_input_tokens + other.cached_input_tokens,
        )


@dataclass(frozen=True, slots=True)
class ChatResponse:
    content: str
    model: str
    usage: Usage = field(default_factory=Usage)
    # True when served from evalsentry's local response cache, i.e. no API call was made.
    from_cache: bool = False


class ChatModel(Protocol):
    """Anything that can complete a chat request."""

    @property
    def endpoint(self) -> str:
        """Identifies where requests go, so equal requests to different providers differ."""
        ...

    async def complete(self, request: ChatRequest) -> ChatResponse: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class ModelHandle:
    """A client bound to a model name and sampling settings."""

    client: ChatModel
    model: str
    temperature: float = 0.0

    async def complete(
        self, messages: tuple[Message, ...], *, json_schema: dict[str, Any] | None = None
    ) -> ChatResponse:
        return await self.client.complete(
            ChatRequest(
                model=self.model,
                messages=messages,
                temperature=self.temperature,
                json_schema=json_schema,
            )
        )
