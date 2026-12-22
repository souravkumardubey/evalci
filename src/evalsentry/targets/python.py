"""Target that calls a Python function in-process."""

from __future__ import annotations

import asyncio
import importlib
import inspect
from collections.abc import Callable
from typing import Any

from pydantic import JsonValue

from evalsentry.config.schema import PythonTargetConfig
from evalsentry.errors import ConfigError


class PythonTarget:
    """Calls ``module:function`` with the test input as its only argument.

    Async functions are awaited; sync functions run in a worker thread so a
    blocking call (e.g. a sync LLM SDK) does not stall concurrent tests.
    """

    def __init__(self, config: PythonTargetConfig) -> None:
        self._function = _import_function(config.function)
        self._is_async = inspect.iscoroutinefunction(self._function)

    async def invoke(self, test_input: JsonValue) -> JsonValue:
        if self._is_async:
            result: JsonValue = await self._function(test_input)
        else:
            result = await asyncio.to_thread(self._function, test_input)
        return result

    async def aclose(self) -> None:
        return None


def _import_function(reference: str) -> Callable[..., Any]:
    module_name, _, attribute = reference.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise ConfigError(f"python target {reference!r}: cannot import {module_name!r}") from exc

    function: object = getattr(module, attribute, None)
    if not callable(function):
        raise ConfigError(f"python target {reference!r}: {attribute!r} is not a callable")
    return function
