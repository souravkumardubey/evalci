"""Assertion base class and the registry that maps YAML ``type`` names to classes."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from evalci.config.schema import AssertionSpec
from evalci.errors import ConfigError

_PREVIEW_CHARS = 120


@dataclass(frozen=True, slots=True)
class Observation:
    """What a single invocation of the target produced."""

    output: JsonValue
    latency_ms: float


@dataclass(frozen=True, slots=True)
class AssertionResult:
    type: str
    passed: bool
    message: str


class Assertion(BaseModel, ABC):
    """Base class for assertions.

    Subclasses declare their parameters as Pydantic fields, so params from the
    suite file are validated when the suite is compiled rather than mid-run.
    ``evaluate`` is async so assertions that call models (e.g. LLM judges) fit
    the same interface.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    type_name: ClassVar[str]

    @abstractmethod
    async def evaluate(self, observation: Observation) -> AssertionResult: ...

    def _result(self, passed: bool, message: str) -> AssertionResult:
        return AssertionResult(type=self.type_name, passed=passed, message=message)


_REGISTRY: dict[str, type[Assertion]] = {}


def register_assertion[A: type[Assertion]](name: str) -> Callable[[A], A]:
    """Class decorator that makes an assertion available under ``type: <name>``."""

    def decorator(cls: A) -> A:
        if name in _REGISTRY:
            raise ValueError(f"assertion type {name!r} is already registered")
        cls.type_name = name
        _REGISTRY[name] = cls
        return cls

    return decorator


def registered_types() -> list[str]:
    return sorted(_REGISTRY)


def build_assertion(spec: AssertionSpec) -> Assertion:
    cls = _REGISTRY.get(spec.type)
    if cls is None:
        available = ", ".join(registered_types())
        raise ConfigError(f"unknown assertion type {spec.type!r} (available: {available})")
    try:
        return cls.model_validate(spec.params)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or '<params>'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(f"invalid params for assertion {spec.type!r}: {details}") from exc


def as_text(output: JsonValue) -> str:
    return output if isinstance(output, str) else json.dumps(output)


def preview(output: JsonValue) -> str:
    text = as_text(output)
    return text if len(text) <= _PREVIEW_CHARS else f"{text[:_PREVIEW_CHARS]}..."
