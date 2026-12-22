from typing import Any

import pytest
from pydantic import JsonValue

from evalsentry.assertions import EvalContext, Observation, build_assertion
from evalsentry.config import AssertionSpec


async def _evaluate(spec: dict[str, Any], output: JsonValue, latency_ms: float = 10.0) -> bool:
    assertion = build_assertion(AssertionSpec.model_validate(spec))
    result = await assertion.evaluate(
        Observation(input="in", output=output, latency_ms=latency_ms), EvalContext()
    )
    assert result.type == spec["type"]
    return result.passed


@pytest.mark.parametrize(
    ("spec", "output", "expected"),
    [
        ({"type": "equals", "value": {"a": [1, 2]}}, {"a": [1, 2]}, True),
        ({"type": "equals", "value": "yes"}, "Yes", False),
        ({"type": "contains", "value": "refund"}, "Your refund is on its way", True),
        ({"type": "contains", "value": "REFUND"}, "Your refund is on its way", False),
        ({"type": "contains", "value": "REFUND", "case_sensitive": False}, "a refund", True),
        ({"type": "contains", "value": '"id": 7'}, {"id": 7}, True),
        ({"type": "not_contains", "value": "guarantee"}, "We will try", True),
        ({"type": "not_contains", "value": "guarantee"}, "We guarantee it", False),
        ({"type": "regex", "pattern": r"order #\d+"}, "See order #123", True),
        ({"type": "regex", "pattern": "^sorry", "ignore_case": True}, "Sorry!", True),
        ({"type": "regex", "pattern": "^sorry"}, "Sorry!", False),
    ],
)
async def test_text_and_equality_assertions(
    spec: dict[str, Any], output: JsonValue, expected: bool
) -> None:
    assert await _evaluate(spec, output) is expected


SCHEMA = {
    "type": "object",
    "properties": {"intent": {"enum": ["refund", "other"]}},
    "required": ["intent"],
}


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ({"intent": "refund"}, True),
        ('{"intent": "other"}', True),
        ('{"intent": "unknown"}', False),
        ({}, False),
        ("not json", False),
    ],
)
async def test_json_schema_validates_objects_and_json_strings(
    output: JsonValue, expected: bool
) -> None:
    assert await _evaluate({"type": "json_schema", "schema": SCHEMA}, output) is expected


async def test_json_schema_failure_message_points_at_violation() -> None:
    assertion = build_assertion(
        AssertionSpec.model_validate({"type": "json_schema", "schema": SCHEMA})
    )
    result = await assertion.evaluate(
        Observation(input="in", output={"intent": "x"}, latency_ms=1), EvalContext()
    )

    assert result.message.startswith("schema violation at intent:")


@pytest.mark.parametrize(("latency_ms", "expected"), [(500.0, True), (500.1, False)])
async def test_max_latency(latency_ms: float, expected: bool) -> None:
    spec = {"type": "max_latency_ms", "value": 500}
    assert await _evaluate(spec, "ok", latency_ms=latency_ms) is expected
