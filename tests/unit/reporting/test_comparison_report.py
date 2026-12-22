import json
from datetime import UTC, datetime

from rich.console import Console

from evalsentry.compare import Comparison, MetricChange, compare_runs
from evalsentry.models import RunResult, SampleResult, TestResult, TestStatus, aggregate_status
from evalsentry.reporting import (
    comparison_to_json,
    comparison_to_markdown,
    render_comparison,
)
from evalsentry.reporting.comparison import metric_line
from evalsentry.stats import Interval

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _test(test_id: str, passes: int, total: int, suite: str = "bot") -> TestResult:
    samples = tuple(
        SampleResult(status=TestStatus.PASSED if i < passes else TestStatus.FAILED)
        for i in range(total)
    )
    return TestResult(
        suite=suite, test_id=test_id, status=aggregate_status(samples, 1.0), samples=samples
    )


def _comparison() -> Comparison:
    stable = [_test(f"stable-{i}", 5, 5) for i in range(4)]
    base = RunResult(
        run_id="base1234abcd",
        started_at=T0,
        finished_at=T0,
        results=(
            _test("refund", 5, 5),
            _test("greeting", 0, 5),
            _test("one-shot", 1, 1),
            _test("old", 5, 5),
            *stable,
        ),
    )
    head = RunResult(
        run_id="head5678efgh",
        started_at=T0,
        finished_at=T0,
        results=(
            _test("refund", 0, 5),
            _test("greeting", 5, 5),
            _test("one-shot", 0, 1),
            _test("pipe|name", 5, 5),
            *stable,
        ),
    )
    return compare_runs(base, head)


def test_console_lists_changes_first_and_hides_unchanged() -> None:
    console = Console(record=True, width=160, color_system=None)

    render_comparison(_comparison(), console)

    text = console.export_text()
    assert "Comparing base base1234 → head head5678 (alpha 0.05)" in text
    assert "Pass rate:" in text
    assert text.index("regressed") < text.index("improved")
    assert "regressed (unverified)" in text
    assert "stable-0" not in text
    assert "2 regressed (1 unverified), 1 improved, 1 added, 1 removed, 4 unchanged" in text


def test_console_verbose_includes_unchanged_tests() -> None:
    console = Console(record=True, width=160, color_system=None)

    render_comparison(_comparison(), console, verbose=True)

    assert "stable-0" in console.export_text()


def test_markdown_has_headline_table_and_unverified_note() -> None:
    markdown = comparison_to_markdown(_comparison())

    assert "🔴 **Regressions detected**" in markdown
    assert "| 🔴 | regressed | `bot/refund` | 5/5 | 0/5 |" in markdown
    assert "`bot/pipe\\|name`" in markdown
    assert "run with `--samples 5`" in markdown
    assert "stable-0" not in markdown


def test_markdown_reports_clean_comparisons() -> None:
    run = RunResult(run_id="r", started_at=T0, finished_at=T0, results=(_test("t", 5, 5),))

    assert "🟢 **No significant regressions**" in comparison_to_markdown(compare_runs(run, run))


def test_json_report_is_complete_and_versioned() -> None:
    report = json.loads(comparison_to_json(_comparison()))

    assert report["schema_version"] == 1
    assert report["has_regressions"] is True
    assert report["summary"]["regressed"] == 2
    assert report["pass_rate"]["tests"] == 7
    refund = next(t for t in report["tests"] if t["test_id"] == "refund")
    assert refund["change"] == "regressed"
    assert refund["base"]["passed_samples"] == 5
    assert refund["head"]["pass_rate"] == 0.0
    assert refund["adjusted_p"] is not None


def test_metric_line_uses_percentage_points_for_pass_rate() -> None:
    metric = MetricChange(
        base=0.91, head=0.84, tests=40, interval=Interval(-0.07, -0.12, -0.02, 0.95)
    )

    assert metric_line("Pass rate", metric, percent=True) == (
        "Pass rate: 91.0% → 84.0% (-7.0 pts, 95% CI [-12.0, -2.0] pts, significant)"
    )
    score = MetricChange(base=4.5, head=4.1, tests=1, interval=None)
    assert metric_line("Judge score", score, percent=False) == (
        "Judge score: 4.50 → 4.10 (-0.40, too few tests for a confidence interval)"
    )
