"""Deterministic built-in assertions."""

from __future__ import annotations

import json
import re
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import Field, JsonValue, PositiveFloat, field_validator

from evalsentry.assertions.registry import (
    Assertion,
    AssertionResult,
    EvalContext,
    Observation,
    as_text,
    preview,
    register_assertion,
)


@register_assertion("equals")
class Equals(Assertion):
    value: JsonValue

    async def evaluate(self, observation: Observation, context: EvalContext) -> AssertionResult:
        if observation.output == self.value:
            return self._result(True, "output equals expected value")
        return self._result(
            False, f"expected {preview(self.value)!r}, got {preview(observation.output)!r}"
        )


class _SubstringAssertion(Assertion):
    value: str
    case_sensitive: bool = True

    def _found(self, output: JsonValue) -> bool:
        haystack = as_text(output)
        if self.case_sensitive:
            return self.value in haystack
        return self.value.casefold() in haystack.casefold()


@register_assertion("contains")
class Contains(_SubstringAssertion):
    async def evaluate(self, observation: Observation, context: EvalContext) -> AssertionResult:
        if self._found(observation.output):
            return self._result(True, f"output contains {self.value!r}")
        return self._result(
            False, f"expected output to contain {self.value!r}, got {preview(observation.output)!r}"
        )


@register_assertion("not_contains")
class NotContains(_SubstringAssertion):
    async def evaluate(self, observation: Observation, context: EvalContext) -> AssertionResult:
        if self._found(observation.output):
            return self._result(False, f"output unexpectedly contains {self.value!r}")
        return self._result(True, f"output does not contain {self.value!r}")


@register_assertion("regex")
class Regex(Assertion):
    pattern: str
    ignore_case: bool = False

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, pattern: str) -> str:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"invalid regular expression: {exc}") from exc
        return pattern

    async def evaluate(self, observation: Observation, context: EvalContext) -> AssertionResult:
        flags = re.IGNORECASE if self.ignore_case else 0
        if re.search(self.pattern, as_text(observation.output), flags):
            return self._result(True, f"output matches /{self.pattern}/")
        return self._result(
            False, f"expected output to match /{self.pattern}/, got {preview(observation.output)!r}"
        )


@register_assertion("json_schema")
class JsonSchema(Assertion):
    """Validates the output against a JSON Schema.

    String outputs are parsed as JSON first, since LLMs usually return JSON as text.
    """

    # Aliased because a field named "schema" would shadow BaseModel.schema().
    schema_: dict[str, Any] = Field(alias="schema")

    @field_validator("schema_")
    @classmethod
    def _valid_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError(f"invalid JSON Schema: {exc.message}") from exc
        return schema

    async def evaluate(self, observation: Observation, context: EvalContext) -> AssertionResult:
        document = observation.output
        if isinstance(document, str):
            try:
                document = json.loads(document)
            except ValueError:
                return self._result(False, f"output is not valid JSON: {preview(document)!r}")

        error = next(iter(Draft202012Validator(self.schema_).iter_errors(document)), None)
        if error is None:
            return self._result(True, "output matches schema")
        location = "/".join(str(part) for part in error.absolute_path) or "<root>"
        return self._result(False, f"schema violation at {location}: {error.message}")


@register_assertion("max_latency_ms")
class MaxLatencyMs(Assertion):
    value: PositiveFloat

    async def evaluate(self, observation: Observation, context: EvalContext) -> AssertionResult:
        passed = observation.latency_ms <= self.value
        comparison = "<=" if passed else ">"
        return self._result(
            passed, f"latency {observation.latency_ms:.0f}ms {comparison} {self.value:.0f}ms"
        )
