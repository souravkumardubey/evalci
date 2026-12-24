import asyncio
from typing import Any

import pytest
from pydantic import JsonValue

from evalsentry.assertions import (
    Assertion,
    AssertionResult,
    EvalContext,
    Observation,
    register_assertion,
)
from evalsentry.config import Suite, TargetConfig
from evalsentry.errors import ConfigError
from evalsentry.models import TestStatus
from evalsentry.runner import run_suites
from evalsentry.targets import Target


class FakeTarget:
    """Echoes input; special inputs simulate failures and slow responses."""

    def __init__(self) -> None:
        self.in_flight = 0
        self.max_in_flight = 0
        self.calls = 0
        self.closed = False

    async def invoke(self, test_input: JsonValue) -> JsonValue:
        self.calls += 1
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0.01)
            if test_input == "boom":
                raise RuntimeError("upstream exploded")
            if test_input == "slow":
                await asyncio.sleep(1)
            return test_input
        finally:
            self.in_flight -= 1

    async def aclose(self) -> None:
        self.closed = True


def _suite(
    *tests: dict[str, Any], name: str = "demo", defaults: dict[str, Any] | None = None
) -> Suite:
    return Suite.model_validate(
        {
            "suite": name,
            "target": {"type": "python", "function": "unused:fn"},
            "defaults": defaults or {},
            "tests": list(tests),
        }
    )


def _test(test_id: str, test_input: str, expect: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": test_id,
        "input": test_input,
        "assert": [{"type": "equals", "value": expect}],
        **extra,
    }


def _factory(target: FakeTarget) -> Any:
    def factory(_: TargetConfig) -> Target:
        return target

    return factory


async def test_statuses_cover_pass_fail_error_and_timeout() -> None:
    target = FakeTarget()
    suite = _suite(
        _test("pass", "hi", "hi"),
        _test("fail", "hi", "bye"),
        _test("error", "boom", "x"),
        _test("timeout", "slow", "x", timeout_s=0.05),
    )

    run = await run_suites([suite], target_factory=_factory(target))

    by_id = {r.test_id: r for r in run.results}
    assert [r.test_id for r in run.results] == ["pass", "fail", "error", "timeout"]
    assert run.results[0].fingerprint == suite.fingerprint_for(suite.tests[0])
    assert by_id["pass"].status is TestStatus.PASSED
    assert by_id["fail"].status is TestStatus.FAILED
    assert by_id["fail"].samples[0].assertions[0].message == "expected 'bye', got 'hi'"
    assert by_id["error"].status is TestStatus.ERROR
    assert by_id["error"].samples[0].error == "RuntimeError: upstream exploded"
    assert by_id["timeout"].samples[0].error == "timed out after 0.05s"
    latency = by_id["pass"].mean_latency_ms
    assert latency is not None
    assert latency > 0
    assert not run.ok
    assert target.closed


@pytest.mark.parametrize("concurrency", [1, 3])
async def test_concurrency_limit_is_respected_across_suites(concurrency: int) -> None:
    target = FakeTarget()
    suites = [
        _suite(*(_test(f"t{i}", "x", "x") for i in range(4)), name=name) for name in ("a", "b")
    ]

    run = await run_suites(suites, concurrency=concurrency, target_factory=_factory(target))

    assert run.ok
    assert len(run.results) == 8
    assert target.max_in_flight == concurrency


async def test_invalid_assertion_fails_before_any_target_call() -> None:
    target = FakeTarget()
    suite = Suite.model_validate(
        {
            "suite": "demo",
            "target": {"type": "python", "function": "unused:fn"},
            "tests": [{"id": "t", "input": "x", "assert": [{"type": "no_such_type"}]}],
        }
    )

    with pytest.raises(ConfigError, match="unknown assertion type"):
        await run_suites([suite], target_factory=_factory(target))
    assert target.calls == 0


async def test_on_result_is_called_for_every_test() -> None:
    seen: list[str] = []
    suite = _suite(_test("a", "x", "x"), _test("b", "x", "y"))

    await run_suites(
        [suite], target_factory=_factory(FakeTarget()), on_result=lambda r: seen.append(r.test_id)
    )

    assert sorted(seen) == ["a", "b"]


async def test_assertions_receive_the_test_input() -> None:
    @register_assertion("test_echoes_input")
    class EchoesInput(Assertion):
        async def evaluate(self, observation: Observation, context: EvalContext) -> AssertionResult:
            return self._result(observation.input == observation.output, "compared")

    suite = Suite.model_validate(
        {
            "suite": "demo",
            "target": {"type": "python", "function": "unused:fn"},
            "tests": [{"id": "t", "input": {"q": 1}, "assert": [{"type": "test_echoes_input"}]}],
        }
    )

    run = await run_suites([suite], target_factory=_factory(FakeTarget()))

    assert run.ok


class FlakyTarget:
    """Answers correctly on every `period`-th call, otherwise wrongly."""

    def __init__(self, period: int) -> None:
        self.period = period
        self.calls = 0

    async def invoke(self, test_input: JsonValue) -> JsonValue:
        self.calls += 1
        return test_input if self.calls % self.period == 0 else "wrong"

    async def aclose(self) -> None:
        return None


def _flaky_factory(target: FlakyTarget) -> Any:
    def factory(_: TargetConfig) -> Target:
        return target

    return factory


@pytest.mark.parametrize(("min_pass_rate", "expected"), [(0.5, "passed"), (0.6, "failed")])
async def test_samples_pass_when_pass_rate_reaches_minimum(
    min_pass_rate: float, expected: str
) -> None:
    target = FlakyTarget(period=2)
    suite = _suite(_test("t", "x", "x"), defaults={"samples": 4, "min_pass_rate": min_pass_rate})

    run = await run_suites([suite], target_factory=_flaky_factory(target))

    (result,) = run.results
    assert target.calls == 4
    assert len(result.samples) == 4
    assert result.pass_rate == 0.5
    assert result.min_pass_rate == min_pass_rate
    assert result.status.value == expected


async def test_one_errored_sample_makes_the_test_an_error() -> None:
    suite = _suite(_test("t", "boom", "boom", samples=3, min_pass_rate=0.1))

    run = await run_suites([suite], target_factory=_factory(FakeTarget()))

    assert run.results[0].status is TestStatus.ERROR


async def test_samples_argument_overrides_suite_and_respects_concurrency() -> None:
    target = FakeTarget()
    suite = _suite(_test("a", "x", "x", samples=1), _test("b", "x", "x"))

    run = await run_suites([suite], samples=5, concurrency=3, target_factory=_factory(target))

    assert [len(r.samples) for r in run.results] == [5, 5]
    assert target.calls == 10
    assert target.max_in_flight == 3


async def test_suite_wide_assertions_are_evaluated() -> None:
    suite = _suite(
        {"id": "match", "input": "x"},
        {"id": "mismatch", "input": "y"},
        defaults={"assert": [{"type": "equals", "value": "x"}]},
    )

    run = await run_suites([suite], target_factory=_factory(FakeTarget()))

    assert [r.status for r in run.results] == [TestStatus.PASSED, TestStatus.FAILED]
