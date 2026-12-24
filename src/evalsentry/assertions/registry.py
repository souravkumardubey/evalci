"""Assertion base class and the registry that maps YAML ``type`` names to classes."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from evalsentry.config.schema import AssertionSpec
from evalsentry.errors import ConfigError
from evalsentry.llm import ModelHandle

_PREVIEW_CHARS = 120


@dataclass(frozen=True, slots=True)
class Observation:
    """A single invocation of the target: what went in and what came out."""

    input: JsonValue
    output: JsonValue
    latency_ms: float


@dataclass(frozen=True, slots=True)
class EvalContext:
    """Run-level services available to assertions."""

    judge: ModelHandle | None = None


@dataclass(frozen=True, slots=True)
class AssertionResult:
    type: str
    passed: bool
    message: str
    # Graded assertions (e.g. llm_judge) also report a numeric score.
    score: float | None = None


class Assertion(BaseModel, ABC):
    """Base class for assertions.

    Subclasses declare their parameters as Pydantic fields, so params from the
    suite file are validated when the suite is compiled rather than mid-run.
    ``evaluate`` is async so assertions that call models (e.g. LLM judges) fit
    the same interface.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    type_name: ClassVar[str]
    # Set by assertions that call EvalContext.judge, so suites without a judge fail fast.
    requires_judge: ClassVar[bool] = False

    @abstractmethod
    async def evaluate(self, observation: Observation, context: EvalContext) -> AssertionResult: ...

    def _result(self, passed: bool, message: str, score: float | None = None) -> AssertionResult:
        return AssertionResult(type=self.type_name, passed=passed, message=message, score=score)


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


def assertion_class(name: str) -> type[Assertion]:
    return _REGISTRY[name]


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
