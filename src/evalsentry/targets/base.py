"""The interface between evalsentry and the system under test."""

from __future__ import annotations

from typing import Protocol

from pydantic import JsonValue


class Target(Protocol):
    """Something that turns a test input into an output to assert on.

    Targets do not enforce timeouts or measure latency; the runner does both
    uniformly for every target type.
    """

    async def invoke(self, test_input: JsonValue) -> JsonValue: ...

    async def aclose(self) -> None: ...
