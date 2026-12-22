import json
from datetime import UTC, datetime, timedelta

import pytest
from rich.console import Console

from evalsentry.assertions import AssertionResult
from evalsentry.llm import Usage
from evalsentry.llm.metering import UsageSummary
from evalsentry.models import RunResult, SampleResult, TestResult, TestStatus
from evalsentry.reporting import render_run, run_to_json

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _run(*results: TestResult) -> RunResult:
    return RunResult(
        run_id="abcdef1234567890",
        started_at=T0,
        finished_at=T0 + timedelta(seconds=2.5),
        results=results,
    )


def _single(test_id: str, sample: SampleResult) -> TestResult:
    return TestResult(suite="bot", test_id=test_id, status=sample.status, samples=(sample,))


PASSED = _single(
    "greets",
    SampleResult(
        status=TestStatus.PASSED,
        output="hello",
        latency_ms=40,
        assertions=(
            AssertionResult(type="contains", passed=True, message="output contains 'hello'"),
        ),
    ),
)
FAILED = _single(
    "refund",
    SampleResult(
        status=TestStatus.FAILED,
        output="no idea",
        latency_ms=55,
        assertions=(
            AssertionResult(type="max_latency_ms", passed=True, message="latency 55ms <= 100ms"),
            AssertionResult(
                type="contains", passed=False, message="expected output to contain 'x'"
            ),
        ),
    ),
)
ERRORED = _single("slow", SampleResult(status=TestStatus.ERROR, error="timed out"))


def _render(run: RunResult, *, verbose: bool = False) -> str:
    console = Console(record=True, width=160, color_system=None)
    render_run(run, console, verbose=verbose)
    return console.export_text()


def test_console_lists_only_problems_and_their_reasons_by_default() -> None:
    text = _render(_run(PASSED, FAILED, ERRORED))

    assert "greets" not in text
    assert "contains: expected output to contain 'x'" in text
    assert "latency 55ms" not in text  # passing assertions of a failed test are hidden
    assert "timed out" in text
    assert "1 passed, 1 failed, 1 error in 2.5s (run abcdef12)" in text


@pytest.mark.parametrize("verbose", [True, False])
def test_console_all_passing_run(verbose: bool) -> None:
    text = _render(_run(PASSED), verbose=verbose)

    assert ("greets" in text) is verbose
    assert "1 passed in 2.5s" in text


def test_json_report_contains_summary_and_results() -> None:
    report = json.loads(run_to_json(_run(PASSED, FAILED, ERRORED)))

    assert report["schema_version"] == 2
    assert report["ok"] is False
    assert report["summary"] == {"total": 3, "passed": 1, "failed": 1, "error": 1}
    assert report["usage"]["cost_usd"] == 0.0
    assert report["results"][1]["pass_rate"] == 0.0
    assert report["results"][1]["mean_score"] is None
    assert report["results"][1]["samples"][0]["assertions"][1] == {
        "type": "contains",
        "passed": False,
        "message": "expected output to contain 'x'",
        "score": None,
    }


def _judged(passed: bool, score: int) -> SampleResult:
    return SampleResult(
        status=TestStatus.PASSED if passed else TestStatus.FAILED,
        output="reply",
        latency_ms=100,
        assertions=(
            AssertionResult(
                type="llm_judge", passed=passed, message=f"{score}/5: reason {score}", score=score
            ),
        ),
    )


def test_console_shows_sample_pass_rate_mean_score_and_failing_reason() -> None:
    result = TestResult(
        suite="bot",
        test_id="tone",
        status=TestStatus.FAILED,
        samples=(_judged(True, 5), _judged(False, 2), _judged(True, 4)),
        min_pass_rate=1.0,
    )

    text = _render(_run(result))

    assert "failed 2/3" in text
    assert "3.7" in text  # mean judge score
    assert "llm_judge: 2/5: reason 2" in text


def test_console_hides_score_column_and_usage_line_without_judge_calls() -> None:
    text = _render(_run(FAILED))

    assert "Score" not in text
    assert "judge:" not in text


def test_console_reports_judge_usage_and_cost() -> None:
    run = RunResult(
        run_id="abcdef1234567890",
        started_at=T0,
        finished_at=T0 + timedelta(seconds=1),
        results=(PASSED,),
        usage=UsageSummary(
            calls=42, cache_hits=30, usage=Usage(15_000, 3_200), cost_usd=0.0041, unpriced_calls=2
        ),
    )

    text = _render(run)

    assert "judge: 42 calls (30 cached), 18.2k tokens, $0.0041 + 2 unpriced" in text
