"""Execute eval suites against their targets."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from evalci.assertions import Assertion, EvalContext, Observation, build_assertion
from evalci.config.schema import Suite, TargetConfig, TestCase
from evalci.models import RunResult, TestResult, TestStatus
from evalci.targets import Target, create_target

DEFAULT_CONCURRENCY = 4

TargetFactory = Callable[[TargetConfig], Target]
ResultCallback = Callable[[TestResult], None]


@dataclass(frozen=True, slots=True)
class _CompiledTest:
    suite: Suite
    test: TestCase
    assertions: tuple[Assertion, ...]
    target: Target
    context: EvalContext


async def run_suites(
    suites: Sequence[Suite],
    *,
    concurrency: int = DEFAULT_CONCURRENCY,
    target_factory: TargetFactory = create_target,
    on_result: ResultCallback | None = None,
) -> RunResult:
    """Run every test in ``suites`` and collect results in declaration order.

    All assertions and targets are built before the first test runs, so
    configuration mistakes raise ``ConfigError`` without calling any target.
    ``concurrency`` bounds in-flight tests across all suites.

    A timed-out sync Python target cannot be interrupted: its worker thread
    finishes in the background while the test is reported as an error.
    """
    if concurrency < 1:
        raise ValueError("concurrency must be at least 1")

    compiled_assertions = [
        [tuple(build_assertion(spec) for spec in test.assertions) for test in suite.tests]
        for suite in suites
    ]
    targets: list[Target] = []
    try:
        for suite in suites:
            targets.append(target_factory(suite.target))

        work = [
            _CompiledTest(suite, test, assertions, target, EvalContext())
            for suite, target, per_test in zip(suites, targets, compiled_assertions, strict=True)
            for test, assertions in zip(suite.tests, per_test, strict=True)
        ]
        semaphore = asyncio.Semaphore(concurrency)
        started_at = datetime.now(UTC)

        async def run_one(item: _CompiledTest) -> TestResult:
            async with semaphore:
                result = await _run_test(item)
            if on_result is not None:
                on_result(result)
            return result

        results = await asyncio.gather(*(run_one(item) for item in work))
        return RunResult(
            run_id=uuid.uuid4().hex,
            started_at=started_at,
            finished_at=datetime.now(UTC),
            results=tuple(results),
        )
    finally:
        await asyncio.gather(*(target.aclose() for target in targets), return_exceptions=True)


async def _run_test(item: _CompiledTest) -> TestResult:
    suite, test = item.suite, item.test
    timeout_s = suite.timeout_for(test)

    started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_s):
            output = await item.target.invoke(test.input)
    except TimeoutError:
        return _error(suite, test, f"timed out after {timeout_s:g}s")
    except Exception as exc:  # the target is user code and may raise anything
        return _error(suite, test, f"{type(exc).__name__}: {exc}")
    latency_ms = (time.perf_counter() - started) * 1000

    observation = Observation(input=test.input, output=output, latency_ms=latency_ms)
    try:
        assertion_results = tuple(
            [await a.evaluate(observation, item.context) for a in item.assertions]
        )
    except Exception as exc:  # custom assertions are user code too
        return _error(suite, test, f"assertion raised {type(exc).__name__}: {exc}", observation)

    passed = all(result.passed for result in assertion_results)
    return TestResult(
        suite=suite.name,
        test_id=test.id,
        status=TestStatus.PASSED if passed else TestStatus.FAILED,
        output=output,
        latency_ms=latency_ms,
        assertions=assertion_results,
    )


def _error(
    suite: Suite, test: TestCase, message: str, observation: Observation | None = None
) -> TestResult:
    return TestResult(
        suite=suite.name,
        test_id=test.id,
        status=TestStatus.ERROR,
        output=observation.output if observation else None,
        latency_ms=observation.latency_ms if observation else None,
        error=message,
    )
