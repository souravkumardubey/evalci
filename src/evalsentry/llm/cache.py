"""Local response cache for model calls.

Re-running an eval suite usually sends many identical judge requests (the
app's output did not change, so neither did the judge prompt). Serving those
from disk makes re-runs faster, free and reproducible.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Self

from evalsentry.errors import StorageError
from evalsentry.llm.base import ChatModel, ChatRequest, ChatResponse, Usage

DEFAULT_CACHE_PATH = Path(".evalsentry") / "cache.db"
_SCHEMA_VERSION = 1
_SCHEMA = """
CREATE TABLE responses (
    key         TEXT PRIMARY KEY,
    endpoint    TEXT NOT NULL,
    model       TEXT NOT NULL,
    content     TEXT NOT NULL,
    usage       TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
"""


class CacheMode(StrEnum):
    USE = "use"  # read hits, store misses
    REFRESH = "refresh"  # always call the model, overwrite stored responses
    OFF = "off"  # bypass the cache entirely


class ResponseCache:
    def __init__(self, path: Path = DEFAULT_CACHE_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        try:
            self._migrate()
        except BaseException:
            self._conn.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    def get(self, key: str) -> ChatResponse | None:
        row = self._conn.execute(
            "SELECT model, content, usage FROM responses WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        model, content, usage = row
        return ChatResponse(
            content=content, model=model, usage=Usage(**json.loads(usage)), from_cache=True
        )

    def put(self, key: str, endpoint: str, response: ChatResponse) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO responses "
                "(key, endpoint, model, content, usage, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    key,
                    endpoint,
                    response.model,
                    response.content,
                    json.dumps(asdict(response.usage)),
                    datetime.now(UTC).isoformat(),
                ),
            )

    def _migrate(self) -> None:
        (version,) = self._conn.execute("PRAGMA user_version").fetchone()
        if version > _SCHEMA_VERSION:
            raise StorageError(f"response cache uses schema v{version}; upgrade evalsentry")
        if version == 0:
            self._conn.executescript(
                f"BEGIN;\n{_SCHEMA}\nPRAGMA user_version = {_SCHEMA_VERSION};\nCOMMIT;"
            )


class CachedChatModel:
    """Wraps a ChatModel with a ResponseCache.

    Only deterministic requests (temperature 0) are cached: caching a sampled
    response would freeze randomness the caller asked for.
    """

    def __init__(
        self, inner: ChatModel, cache: ResponseCache, mode: CacheMode = CacheMode.USE
    ) -> None:
        self._inner = inner
        self._cache = cache
        self._mode = mode

    @property
    def endpoint(self) -> str:
        return self._inner.endpoint

    async def complete(self, request: ChatRequest) -> ChatResponse:
        if self._mode is CacheMode.OFF or request.temperature != 0:
            return await self._inner.complete(request)

        key = cache_key(self._inner.endpoint, request)
        if self._mode is CacheMode.USE and (hit := self._cache.get(key)) is not None:
            return hit

        response = await self._inner.complete(request)
        self._cache.put(key, self._inner.endpoint, response)
        return replace(response, from_cache=False)

    async def aclose(self) -> None:
        await self._inner.aclose()


def cache_key(endpoint: str, request: ChatRequest) -> str:
    return hashlib.sha256(f"{endpoint}\n{request.fingerprint()}".encode()).hexdigest()
