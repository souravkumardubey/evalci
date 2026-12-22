import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

from evalsentry.config import JudgeConfig, Suite, TargetConfig
from evalsentry.errors import ConfigError
from evalsentry.llm import ChatModel, ChatRequest, ChatResponse, Usage
from evalsentry.llm.cache import ResponseCache
from evalsentry.models import TestStatus
from evalsentry.runner import run_suites
from evalsentry.targets import Target


class EchoTarget:
    async def invoke(self, test_input: JsonValue) -> JsonValue:
        return f"echo: {test_input}"

    async def aclose(self) -> None:
        return None


class FakeJudge:
    """Passes responses that mention 'refund'; bills 1M input + 1M output tokens per call."""

    endpoint = "fake://judge"

    def __init__(self) -> None:
        self.calls = 0
        self.closed = False

    async def complete(self, request: ChatRequest) -> ChatResponse:
        self.calls += 1
        passed = "refund" in request.messages[-1].content.split("<response>")[1]
        verdict = {"reasoning": "checked", "score": 5 if passed else 1, "pass": passed}
        return ChatResponse(
            content=json.dumps(verdict),
            model=request.model,
            usage=Usage(input_tokens=1_000_000, output_tokens=1_000_000),
        )

    async def aclose(self) -> None:
        self.closed = True


def _suite(judge: dict[str, Any] | None = None) -> Suite:
    data: dict[str, Any] = {
        "suite": "bot",
        "target": {"type": "python", "function": "unused:fn"},
        "tests": [
            {"id": "good", "input": "refund?", "assert": [{"type": "llm_judge", "rubric": "r"}]},
            {"id": "bad", "input": "hello", "assert": [{"type": "llm_judge", "rubric": "r"}]},
        ],
    }
    if judge is not None:
        data["judge"] = judge
    return Suite.model_validate(data)


PRICED_JUDGE = {"model": "judge", "pricing": {"input_per_mtok": 1, "output_per_mtok": 2}}


async def _run(suite: Suite, judge: FakeJudge, **kwargs: Any) -> Any:
    def target_factory(_: TargetConfig) -> Target:
        return EchoTarget()

    def judge_factory(config: JudgeConfig) -> ChatModel:
        assert config.model == "judge"
        return judge

    return await run_suites(
        [suite], target_factory=target_factory, judge_client_factory=judge_factory, **kwargs
    )


async def test_judge_verdicts_and_cost_are_reported() -> None:
    judge = FakeJudge()

    run = await _run(_suite(PRICED_JUDGE), judge)

    assert [r.status for r in run.results] == [TestStatus.PASSED, TestStatus.FAILED]
    assert run.results[0].samples[0].assertions[0].score == 5
    assert run.usage.calls == 2
    assert run.usage.cost_usd == pytest.approx(2 * 3.0)
    assert judge.closed


async def test_cached_judge_calls_are_free_on_rerun(tmp_path: Path) -> None:
    with ResponseCache(tmp_path / "cache.db") as cache:
        await _run(_suite(PRICED_JUDGE), FakeJudge(), cache=cache)
        judge = FakeJudge()
        rerun = await _run(_suite(PRICED_JUDGE), judge, cache=cache)

    assert judge.calls == 0
    assert (rerun.usage.calls, rerun.usage.cache_hits, rerun.usage.cost_usd) == (2, 2, 0.0)
    assert [r.status for r in rerun.results] == [TestStatus.PASSED, TestStatus.FAILED]


async def test_budget_turns_remaining_judge_calls_into_errors() -> None:
    judge = FakeJudge()

    run = await _run(_suite(PRICED_JUDGE), judge, max_cost_usd=2.0, concurrency=1)

    assert judge.calls == 1
    assert run.results[0].status is TestStatus.PASSED
    assert run.results[1].status is TestStatus.ERROR
    error = run.results[1].samples[0].error
    assert error is not None
    assert "budget of $2.00 reached" in error


async def test_judge_assertion_without_judge_config_fails_before_any_call() -> None:
    judge = FakeJudge()

    with pytest.raises(ConfigError, match=r"test 'good' uses 'llm_judge'.*needs a `judge`"):
        await _run(_suite(judge=None), judge)
    assert judge.calls == 0


async def test_budget_for_unpriced_judge_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="needs known model pricing"):
        await _run(_suite({"model": "judge"}), FakeJudge(), max_cost_usd=1.0)
