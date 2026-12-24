"""Execute eval suites against their targets."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from evalsentry.assertions import Assertion, EvalContext, Observation, build_assertion
from evalsentry.config.schema import JudgeConfig, Suite, TargetConfig, TestCase
from evalsentry.errors import ConfigError
from evalsentry.llm import ChatModel, ModelHandle, OpenAICompatibleClient
from evalsentry.llm.cache import CachedChatModel, CacheMode, ResponseCache
from evalsentry.llm.metering import CostMeter, MeteredChatModel, Pricing, lookup_pricing
from evalsentry.models import RunResult, SampleResult, TestResult, TestStatus, aggregate_status
from evalsentry.targets import Target, create_target

DEFAULT_CONCURRENCY = 4

TargetFactory = Callable[[TargetConfig], Target]
JudgeClientFactory = Callable[[JudgeConfig], ChatModel]
ResultCallback = Callable[[TestResult], None]


@dataclass(frozen=True, slots=True)
class _CompiledTest:
    suite: Suite
    test: TestCase
    assertions: tuple[Assertion, ...]
    target: Target
    context: EvalContext


def create_judge_client(config: JudgeConfig) -> ChatModel:
    return OpenAICompatibleClient(
        base_url=str(config.base_url),
        api_key=config.api_key,
        headers=config.headers,
        timeout_s=config.timeout_s,
        max_retries=config.max_retries,
    )


async def run_suites(
    suites: Sequence[Suite],
    *,
    concurrency: int = DEFAULT_CONCURRENCY,
    target_factory: TargetFactory = create_target,
    judge_client_factory: JudgeClientFactory = create_judge_client,
    cache: ResponseCache | None = None,
    cache_mode: CacheMode = CacheMode.USE,
    max_cost_usd: float | None = None,
    samples: int | None = None,
    on_result: ResultCallback | None = None,
) -> RunResult:
    """Run every test in ``suites`` and collect results in declaration order.

    All assertions, targets and judge clients are built before the first test
    runs, so configuration mistakes raise ``ConfigError`` without calling any
    target or model. ``concurrency`` bounds in-flight target calls (samples)
    across all suites. ``samples``, when given, overrides the number of samples
    configured in the suites.

    Judge calls go through the response ``cache`` (when given) and a cost meter
    shared by the whole run; once spend reaches ``max_cost_usd`` further judge
    calls fail and their tests are reported as errors.

    A timed-out sync Python target cannot be interrupted: its worker thread
    finishes in the background while the test is reported as an error.
    """
    if concurrency < 1:
        raise ValueError("concurrency must be at least 1")
    if samples is not None and samples < 1:
        raise ValueError("samples must be at least 1")

    compiled_assertions = [compile_assertions(suite) for suite in suites]

    meter = CostMeter(max_cost_usd)
    targets: list[Target] = []
    judges: list[ChatModel] = []
    try:
        contexts: list[EvalContext] = []
        for suite in suites:
            targets.append(target_factory(suite.target))
            if suite.judge is None:
                contexts.append(EvalContext())
                continue
            judge = _build_judge(suite.judge, judge_client_factory, cache, cache_mode, meter)
            judges.append(judge.client)
            contexts.append(EvalContext(judge=judge))

        work = [
            _CompiledTest(suite, test, assertions, target, context)
            for suite, target, context, per_test in zip(
                suites, targets, contexts, compiled_assertions, strict=True
            )
            for test, assertions in zip(suite.tests, per_test, strict=True)
        ]
        semaphore = asyncio.Semaphore(concurrency)
        started_at = datetime.now(UTC)

        async def run_one(item: _CompiledTest) -> TestResult:
            count = samples if samples is not None else item.suite.samples_for(item.test)
            result = await _run_test(item, count, semaphore)
            if on_result is not None:
                on_result(result)
            return result

        results = await asyncio.gather(*(run_one(item) for item in work))
        return RunResult(
            run_id=uuid.uuid4().hex,
            started_at=started_at,
            finished_at=datetime.now(UTC),
            results=tuple(results),
            usage=meter.summary,
        )
    finally:
        closers = [t.aclose() for t in targets] + [j.aclose() for j in judges]
        await asyncio.gather(*closers, return_exceptions=True)


def compile_assertions(suite: Suite) -> list[tuple[Assertion, ...]]:
    """Build every test's assertions, failing on bad params or a missing judge.

    This is everything that can be checked without calling the target or a
    model; `evalsentry validate` relies on it too.
    """
    compiled = []
    for test in suite.tests:
        try:
            assertions = tuple(build_assertion(spec) for spec in suite.assertions_for(test))
        except ConfigError as exc:
            raise ConfigError(f"suite {suite.name!r}: test {test.id!r}: {exc}") from exc
        if suite.judge is None:
            for assertion in assertions:
                if assertion.requires_judge:
                    raise ConfigError(
                        f"suite {suite.name!r}: test {test.id!r} uses {assertion.type_name!r}, "
                        "which needs a `judge` model configured for the suite"
                    )
        compiled.append(assertions)
    return compiled


def _build_judge(
    config: JudgeConfig,
    factory: JudgeClientFactory,
    cache: ResponseCache | None,
    cache_mode: CacheMode,
    meter: CostMeter,
) -> ModelHandle:
    client = factory(config)
    if cache is not None:
        client = CachedChatModel(client, cache, cache_mode)
    pricing = (
        Pricing(**config.pricing.model_dump())
        if config.pricing is not None
        else lookup_pricing(config.model)
    )
    metered = MeteredChatModel(client, meter, pricing)
    return ModelHandle(client=metered, model=config.model, temperature=config.temperature)


async def _run_test(item: _CompiledTest, count: int, semaphore: asyncio.Semaphore) -> TestResult:
    async def run_sample() -> SampleResult:
        async with semaphore:
            return await _run_sample(item)

    sample_results = tuple(await asyncio.gather(*(run_sample() for _ in range(count))))
    min_pass_rate = item.suite.min_pass_rate_for(item.test)
    return TestResult(
        suite=item.suite.name,
        test_id=item.test.id,
        status=aggregate_status(sample_results, min_pass_rate),
        samples=sample_results,
        min_pass_rate=min_pass_rate,
        fingerprint=item.suite.fingerprint_for(item.test),
    )


async def _run_sample(item: _CompiledTest) -> SampleResult:
    test = item.test
    timeout_s = item.suite.timeout_for(test)

    started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_s):
            output = await item.target.invoke(test.input)
    except TimeoutError:
        return SampleResult(status=TestStatus.ERROR, error=f"timed out after {timeout_s:g}s")
    except Exception as exc:  # the target is user code and may raise anything
        return SampleResult(status=TestStatus.ERROR, error=f"{type(exc).__name__}: {exc}")
    latency_ms = (time.perf_counter() - started) * 1000

    observation = Observation(input=test.input, output=output, latency_ms=latency_ms)
    try:
        assertion_results = tuple(
            [await a.evaluate(observation, item.context) for a in item.assertions]
        )
    except Exception as exc:  # custom assertions are user code too
        return SampleResult(
            status=TestStatus.ERROR,
            output=output,
            latency_ms=latency_ms,
            error=f"assertion raised {type(exc).__name__}: {exc}",
        )

    passed = all(result.passed for result in assertion_results)
    return SampleResult(
        status=TestStatus.PASSED if passed else TestStatus.FAILED,
        output=output,
        latency_ms=latency_ms,
        assertions=assertion_results,
    )
