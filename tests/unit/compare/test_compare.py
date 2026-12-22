from datetime import UTC, datetime

import pytest

from evalsentry.assertions import AssertionResult
from evalsentry.compare import Change, compare_runs
from evalsentry.models import RunResult, SampleResult, TestResult, TestStatus, aggregate_status

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _test(
    test_id: str, passes: int, total: int, *, fingerprint: str | None = "f", error: bool = False
) -> TestResult:
    samples = tuple(
        SampleResult(status=TestStatus.PASSED if i < passes else TestStatus.FAILED)
        for i in range(total)
    )
    if error:
        samples = (*samples, SampleResult(status=TestStatus.ERROR, error="boom"))
    return TestResult(
        suite="bot",
        test_id=test_id,
        status=aggregate_status(samples, 1.0),
        samples=samples,
        fingerprint=fingerprint,
    )


def _run(run_id: str, *tests: TestResult) -> RunResult:
    return RunResult(run_id=run_id, started_at=T0, finished_at=T0, results=tests)


def _changes(base: RunResult, head: RunResult, alpha: float) -> dict[str, Change]:
    return {t.test_id: t.change for t in compare_runs(base, head, alpha=alpha).tests}


def test_significant_drop_is_a_regression_and_noise_is_unchanged() -> None:
    base = _run("b", _test("drop", 5, 5), _test("noise", 4, 5), _test("gain", 0, 5))
    head = _run("h", _test("drop", 0, 5), _test("noise", 3, 5), _test("gain", 5, 5))

    comparison = compare_runs(base, head)

    by_id = {t.test_id: t for t in comparison.tests}
    assert by_id["drop"].change is Change.REGRESSED
    assert by_id["gain"].change is Change.IMPROVED
    assert by_id["noise"].change is Change.UNCHANGED
    assert by_id["drop"].p_value == pytest.approx(1 / 126)
    assert by_id["drop"].pass_rate_delta == -1.0
    assert comparison.has_regressions
    assert comparison.has_drop


def test_multiple_comparison_correction_can_withhold_significance() -> None:
    # 5/5 -> 1/5 has p = 0.048 alone, but not after adjusting across 10 tests.
    base = _run("b", _test("t0", 5, 5), *(_test(f"t{i}", 3, 5) for i in range(1, 10)))
    head = _run("h", _test("t0", 1, 5), *(_test(f"t{i}", 3, 5) for i in range(1, 10)))

    comparison = compare_runs(base, head)

    t0 = comparison.tests[0]
    assert t0.p_value == pytest.approx(12 / 252)
    assert t0.adjusted_p is not None
    assert t0.adjusted_p > 0.05
    assert t0.change is Change.UNCHANGED
    assert not comparison.has_regressions
    assert comparison.has_drop  # still visible to --fail-on any-drop


def test_single_sample_flips_are_reported_as_unverified() -> None:
    base = _run("b", _test("broke", 1, 1), _test("fixed", 0, 1), _test("same", 1, 1))
    head = _run("h", _test("broke", 0, 1), _test("fixed", 1, 1), _test("same", 1, 1))

    tests = {t.test_id: t for t in compare_runs(base, head).tests}

    assert (tests["broke"].change, tests["broke"].unverified) == (Change.REGRESSED, True)
    assert (tests["fixed"].change, tests["fixed"].unverified) == (Change.IMPROVED, True)
    assert (tests["same"].change, tests["same"].unverified) == (Change.UNCHANGED, False)
    assert tests["broke"].p_value is None


def test_added_removed_edited_and_errored_tests_are_not_compared() -> None:
    base = _run(
        "b",
        _test("removed", 5, 5),
        _test("edited", 5, 5, fingerprint="old"),
        _test("legacy", 5, 5, fingerprint=None),
        _test("flaky-infra", 5, 5),
    )
    head = _run(
        "h",
        _test("edited", 0, 5, fingerprint="new"),
        _test("legacy", 5, 5),
        _test("flaky-infra", 4, 4, error=True),
        _test("added", 5, 5),
    )

    comparison = compare_runs(base, head)

    assert [(t.test_id, t.change) for t in comparison.tests] == [
        ("edited", Change.DEFINITION_CHANGED),
        ("legacy", Change.UNCHANGED),  # unknown fingerprint: compared as before
        ("flaky-infra", Change.ERRORED),
        ("added", Change.ADDED),
        ("removed", Change.REMOVED),
    ]
    assert comparison.has_errors
    assert not comparison.has_regressions


def test_alpha_controls_significance() -> None:
    base = _run("b", _test("t", 5, 5))
    head = _run("h", _test("t", 1, 5))

    assert _changes(base, head, alpha=0.05)["t"] is Change.REGRESSED
    assert _changes(base, head, alpha=0.01)["t"] is Change.UNCHANGED
    with pytest.raises(ValueError, match="alpha"):
        compare_runs(base, head, alpha=0)


def _scored(test_id: str, scores: list[int]) -> TestResult:
    samples = tuple(
        SampleResult(
            status=TestStatus.PASSED,
            assertions=(AssertionResult(type="llm_judge", passed=True, message="", score=s),),
        )
        for s in scores
    )
    return TestResult(suite="bot", test_id=test_id, status=TestStatus.PASSED, samples=samples)


def test_overall_pass_rate_change_with_confidence_interval() -> None:
    base = _run("b", *(_test(f"t{i}", 5, 5) for i in range(8)))
    head = _run("h", *(_test(f"t{i}", 3 + i % 2, 5) for i in range(8)))

    comparison = compare_runs(base, head)

    overall = comparison.pass_rate
    assert overall is not None
    assert (overall.base, overall.tests) == (1.0, 8)
    assert overall.head == pytest.approx(0.7)
    assert overall.delta == pytest.approx(-0.3)
    assert overall.interval is not None
    assert overall.interval.high < 0
    assert overall.significant
    assert comparison.score is None  # no graded assertions


def test_overall_score_change_and_exclusions() -> None:
    base = _run("b", _scored("a", [5, 5]), _scored("b", [4, 4]), _test("plain", 5, 5))
    head = _run(
        "h", _scored("a", [3, 3]), _scored("b", [4, 4]), _test("plain", 5, 5), _test("new", 0, 5)
    )

    comparison = compare_runs(base, head)

    assert comparison.pass_rate is not None
    assert comparison.pass_rate.tests == 3  # the added test is not part of the summary
    score = comparison.score
    assert score is not None
    assert (score.base, score.head, score.tests) == (4.5, 3.5, 2)


def test_single_comparable_test_has_no_interval() -> None:
    comparison = compare_runs(_run("b", _test("t", 5, 5)), _run("h", _test("t", 0, 5)))

    assert comparison.pass_rate is not None
    assert comparison.pass_rate.interval is None
    assert not comparison.pass_rate.significant
