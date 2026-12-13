"""Human-readable run report for the terminal."""

from __future__ import annotations

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from evalci.models import RunResult, SampleResult, TestResult, TestStatus

_STATUS_STYLE = {
    TestStatus.PASSED: "green",
    TestStatus.FAILED: "red",
    TestStatus.ERROR: "yellow",
}


def render_run(run: RunResult, console: Console, *, verbose: bool = False) -> None:
    """Print a table of results followed by a one-line summary.

    Only failing and erroring tests are listed unless ``verbose`` is set, so
    large suites stay readable in CI logs.
    """
    shown = [r for r in run.results if verbose or r.status is not TestStatus.PASSED]
    if shown:
        table = Table(show_header=True, header_style="bold", expand=False)
        # Identifiers wrap rather than truncate so they stay searchable in narrow CI logs.
        table.add_column("Suite", overflow="fold")
        table.add_column("Test", overflow="fold")
        table.add_column("Status")
        table.add_column("Latency", justify="right")
        table.add_column("Details", overflow="fold")
        for result in shown:
            style = _STATUS_STYLE[result.status]
            table.add_row(
                escape(result.suite),
                escape(result.test_id),
                f"[{style}]{result.status.value}[/]",
                _latency(result),
                escape(_details(result)),
            )
        console.print(table)

    console.print(summary_line(run))


def summary_line(run: RunResult) -> str:
    parts = [f"[green]{run.count(TestStatus.PASSED)} passed[/]"]
    if failed := run.count(TestStatus.FAILED):
        parts.append(f"[red]{failed} failed[/]")
    if errors := run.count(TestStatus.ERROR):
        parts.append(f"[yellow]{errors} error{'s' if errors != 1 else ''}[/]")
    return f"{', '.join(parts)} in {run.duration_s:.1f}s [dim](run {run.run_id[:8]})[/]"


def _latency(result: TestResult) -> str:
    latency = result.mean_latency_ms
    return "-" if latency is None else f"{latency:.0f}ms"


def _details(result: TestResult) -> str:
    sample = representative_sample(result)
    if sample is None:
        return ""
    if sample.error is not None:
        return sample.error
    failed = [a for a in sample.assertions if not a.passed]
    shown = failed if failed else sample.assertions
    return "\n".join(f"{a.type}: {a.message}" for a in shown)


def representative_sample(result: TestResult) -> SampleResult | None:
    """The sample that best explains the outcome: first error, else first failure."""
    for status in (TestStatus.ERROR, TestStatus.FAILED):
        for sample in result.samples:
            if sample.status is status:
                return sample
    return result.samples[0] if result.samples else None
