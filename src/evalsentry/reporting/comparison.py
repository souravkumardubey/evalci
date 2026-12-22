"""Render a Comparison for terminals, machines and pull-request comments."""

from __future__ import annotations

import json
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from evalsentry.compare import Change, Comparison, MetricChange, TestComparison
from evalsentry.models import RunResult, TestResult, TestStatus

COMPARISON_SCHEMA_VERSION = 1

# Most actionable first: what broke, what can't be judged, then the rest.
CHANGE_ORDER = (
    Change.REGRESSED,
    Change.ERRORED,
    Change.IMPROVED,
    Change.DEFINITION_CHANGED,
    Change.ADDED,
    Change.REMOVED,
    Change.UNCHANGED,
)
_LABEL = {
    Change.REGRESSED: "regressed",
    Change.ERRORED: "errored",
    Change.IMPROVED: "improved",
    Change.DEFINITION_CHANGED: "edited",
    Change.ADDED: "added",
    Change.REMOVED: "removed",
    Change.UNCHANGED: "unchanged",
}
_STYLE = {
    Change.REGRESSED: "red",
    Change.ERRORED: "yellow",
    Change.IMPROVED: "green",
    Change.DEFINITION_CHANGED: "cyan",
    Change.ADDED: "cyan",
    Change.REMOVED: "cyan",
    Change.UNCHANGED: "dim",
}
_ICON = {
    Change.REGRESSED: "🔴",
    Change.ERRORED: "⚠️",
    Change.IMPROVED: "🟢",
    Change.DEFINITION_CHANGED: "✏️",
    Change.ADDED: "🆕",
    Change.REMOVED: "🗑️",
    Change.UNCHANGED: "⚪",
}


# --- shared formatting ------------------------------------------------------------------


def sorted_tests(comparison: Comparison, *, include_unchanged: bool) -> list[TestComparison]:
    rank = {change: i for i, change in enumerate(CHANGE_ORDER)}
    tests = [t for t in comparison.tests if include_unchanged or t.change is not Change.UNCHANGED]
    return sorted(tests, key=lambda t: rank[t.change])


def change_label(test: TestComparison) -> str:
    label = _LABEL[test.change]
    return f"{label} (unverified)" if test.unverified else label


def samples_text(result: TestResult | None) -> str:
    return "-" if result is None else f"{result.passed_samples}/{len(result.samples)}"


def p_text(test: TestComparison) -> str:
    if test.adjusted_p is None:
        return "n=1" if test.unverified else "-"
    return f"{test.adjusted_p:.3f}" if test.adjusted_p >= 0.001 else "<0.001"


def metric_line(name: str, metric: MetricChange, *, percent: bool) -> str:
    """E.g. "Pass rate: 91.0% → 84.0% (-7.0 pts, 95% CI [-12.0, -2.0] pts, significant)".

    Pass-rate differences are in percentage points, not percent, to avoid
    reading a 7-point drop as a 7% relative one.
    """
    scale, unit = (100, " pts") if percent else (1, "")

    def level(value: float) -> str:
        return f"{value * 100:.1f}%" if percent else f"{value:.2f}"

    def diff(value: float) -> str:
        return f"{value * scale:+.{1 if percent else 2}f}"

    line = f"{name}: {level(metric.base)} → {level(metric.head)} ({diff(metric.delta)}{unit}"
    if metric.interval is None:
        return f"{line}, too few tests for a confidence interval)"
    confidence = round(metric.interval.confidence * 100)
    verdict = "significant" if metric.significant else "not significant"
    interval = f"[{diff(metric.interval.low)}, {diff(metric.interval.high)}]{unit}"
    return f"{line}, {confidence}% CI {interval}, {verdict})"


def summary_counts(comparison: Comparison) -> str:
    parts = []
    for change in CHANGE_ORDER:
        tests = comparison.by_change(change)
        if not tests:
            continue
        text = f"{len(tests)} {_LABEL[change]}"
        unverified = sum(t.unverified for t in tests)
        if unverified:
            text += f" ({unverified} unverified)"
        parts.append(text)
    return ", ".join(parts) or "no tests"


def metric_lines(comparison: Comparison) -> list[str]:
    lines = []
    if comparison.pass_rate is not None:
        lines.append(metric_line("Pass rate", comparison.pass_rate, percent=True))
    if comparison.score is not None:
        lines.append(metric_line("Judge score", comparison.score, percent=False))
    if comparison.base_cost_usd or comparison.head_cost_usd:
        lines.append(
            f"Judge cost: ${comparison.base_cost_usd:.4f} → ${comparison.head_cost_usd:.4f}"
        )
    return lines


# --- console ----------------------------------------------------------------------------


def render_comparison(comparison: Comparison, console: Console, *, verbose: bool = False) -> None:
    console.print(
        f"Comparing base [bold]{comparison.base_run_id[:8]}[/] → head "
        f"[bold]{comparison.head_run_id[:8]}[/] [dim](alpha {comparison.alpha:g})[/]",
        highlight=False,
    )
    for line in metric_lines(comparison):
        console.print(escape(line), highlight=False)

    shown = sorted_tests(comparison, include_unchanged=verbose)
    if shown:
        table = Table(show_header=True, header_style="bold", expand=False)
        table.add_column("Change")
        table.add_column("Suite", overflow="fold")
        table.add_column("Test", overflow="fold")
        table.add_column("Base", justify="right")
        table.add_column("Head", justify="right")
        table.add_column("p (adj.)", justify="right")
        for test in shown:
            table.add_row(
                f"[{_STYLE[test.change]}]{escape(change_label(test))}[/]",
                escape(test.suite),
                escape(test.test_id),
                samples_text(test.base),
                samples_text(test.head),
                p_text(test),
            )
        console.print(table)
    console.print(summary_counts(comparison), highlight=False)


# --- JSON -------------------------------------------------------------------------------


def comparison_to_dict(comparison: Comparison) -> dict[str, Any]:
    def metric(m: MetricChange | None) -> dict[str, Any] | None:
        if m is None:
            return None
        interval = m.interval
        return {
            "base": m.base,
            "head": m.head,
            "delta": m.delta,
            "tests": m.tests,
            "ci_low": interval.low if interval else None,
            "ci_high": interval.high if interval else None,
            "confidence": interval.confidence if interval else None,
            "significant": m.significant,
        }

    def side(result: TestResult | None) -> dict[str, Any] | None:
        if result is None:
            return None
        return {
            "status": result.status.value,
            "passed_samples": result.passed_samples,
            "samples": len(result.samples),
            "pass_rate": result.pass_rate,
            "mean_score": result.mean_score,
            "fingerprint": result.fingerprint,
        }

    return {
        "schema_version": COMPARISON_SCHEMA_VERSION,
        "base_run_id": comparison.base_run_id,
        "head_run_id": comparison.head_run_id,
        "alpha": comparison.alpha,
        "has_regressions": comparison.has_regressions,
        "has_errors": comparison.has_errors,
        "summary": {change.value: len(comparison.by_change(change)) for change in Change},
        "pass_rate": metric(comparison.pass_rate),
        "score": metric(comparison.score),
        "cost_usd": {"base": comparison.base_cost_usd, "head": comparison.head_cost_usd},
        "tests": [
            {
                "suite": t.suite,
                "test_id": t.test_id,
                "change": t.change.value,
                "unverified": t.unverified,
                "p_value": t.p_value,
                "adjusted_p": t.adjusted_p,
                "base": side(t.base),
                "head": side(t.head),
            }
            for t in comparison.tests
        ],
    }


def comparison_to_json(comparison: Comparison) -> str:
    return json.dumps(comparison_to_dict(comparison), indent=2)


# --- Markdown ---------------------------------------------------------------------------


def comparison_to_markdown(comparison: Comparison) -> str:
    """GitHub-flavoured Markdown, e.g. for a pull-request comment."""
    if comparison.has_regressions:
        headline = "🔴 **Regressions detected**"
    elif comparison.has_errors:
        headline = "⚠️ **Some tests could not be compared**"
    else:
        headline = "🟢 **No significant regressions**"

    lines = [
        "### evalsentry comparison",
        "",
        f"{headline} · base `{comparison.base_run_id[:8]}` → head "
        f"`{comparison.head_run_id[:8]}` · alpha {comparison.alpha:g}",
        "",
    ]
    lines += [f"- {line}" for line in metric_lines(comparison)]
    lines += ["", f"**{summary_counts(comparison)}**", ""]

    shown = sorted_tests(comparison, include_unchanged=False)
    if shown:
        lines += [
            "| | Change | Test | Base | Head | p (adj.) |",
            "|---|---|---|---:|---:|---:|",
        ]
        lines += [
            f"| {_ICON[t.change]} | {change_label(t)} | `{_md(t.suite)}/{_md(t.test_id)}` | "
            f"{samples_text(t.base)} | {samples_text(t.head)} | {p_text(t)} |"
            for t in shown
        ]
        lines.append("")

    if any(t.unverified for t in comparison.tests):
        lines.append(
            "<sub>Unverified: single-sample tests can't show statistical significance; "
            "run with `--samples 5` or more to confirm.</sub>"
        )
    return "\n".join(lines).rstrip() + "\n"


def _md(text: str) -> str:
    return text.replace("|", "\\|").replace("`", "'")


def missing_baseline_markdown(base_ref: str, head: RunResult) -> str:
    """Report for a head run that has no baseline to compare with yet."""
    counts = ", ".join(
        f"{head.count(status)} {status.value}"
        for status in TestStatus
        if head.count(status) or status is TestStatus.PASSED
    )
    return (
        "### evalsentry comparison\n\n"
        f"🆕 **No baseline yet**: no recorded run matches `{_md(base_ref)}`, so there is "
        f"nothing to compare head `{head.run_id[:8]}` with. Results recorded on "
        f"`{_md(base_ref)}` become the baseline for later comparisons.\n\n"
        f"**This run:** {counts}\n"
    )
