from typing import Any

import pytest

from evalsentry.assertions import (
    Assertion,
    AssertionResult,
    EvalContext,
    Observation,
    build_assertion,
    register_assertion,
    registered_types,
)
from evalsentry.config import AssertionSpec
from evalsentry.errors import ConfigError


def _spec(**data: Any) -> AssertionSpec:
    return AssertionSpec.model_validate(data)


def test_unknown_type_lists_available_types() -> None:
    with pytest.raises(ConfigError, match=r"unknown assertion type 'nope' \(available: .*contains"):
        build_assertion(_spec(type="nope"))


@pytest.mark.parametrize(
    ("spec", "error_fragment"),
    [
        ({"type": "contains"}, "value: Field required"),
        ({"type": "contains", "value": "x", "typo": 1}, "typo: Extra inputs are not permitted"),
        ({"type": "regex", "pattern": "("}, "invalid regular expression"),
        ({"type": "json_schema", "schema": {"type": "nonsense"}}, "invalid JSON Schema"),
        ({"type": "max_latency_ms", "value": 0}, "greater than 0"),
    ],
)
def test_invalid_params_are_reported_at_build_time(
    spec: dict[str, Any], error_fragment: str
) -> None:
    with pytest.raises(ConfigError, match=f"invalid params for assertion '{spec['type']}'") as exc:
        build_assertion(_spec(**spec))
    assert error_fragment in str(exc.value)


async def test_custom_assertions_can_be_registered() -> None:
    @register_assertion("test_is_short")
    class IsShort(Assertion):
        max_chars: int

        async def evaluate(self, observation: Observation, context: EvalContext) -> AssertionResult:
            return self._result(len(str(observation.output)) <= self.max_chars, "checked")

    assertion = build_assertion(_spec(type="test_is_short", max_chars=3))

    assert "test_is_short" in registered_types()
    assert (
        await assertion.evaluate(Observation(input="", output="abc", latency_ms=1), EvalContext())
    ).passed


def test_registering_a_duplicate_name_fails() -> None:
    with pytest.raises(ValueError, match="'contains' is already registered"):

        @register_assertion("contains")
        class Duplicate(Assertion):
            async def evaluate(
                self, observation: Observation, context: EvalContext
            ) -> AssertionResult:
                raise NotImplementedError
