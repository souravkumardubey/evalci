"""Render run results for humans and machines."""

from evalci.reporting.comparison import (
    comparison_to_dict,
    comparison_to_json,
    comparison_to_markdown,
    missing_baseline_markdown,
    render_comparison,
)
from evalci.reporting.console import render_run, summary_line
from evalci.reporting.html_report import comparison_to_html
from evalci.reporting.json_report import run_to_dict, run_to_json

__all__ = [
    "comparison_to_dict",
    "comparison_to_html",
    "comparison_to_json",
    "comparison_to_markdown",
    "missing_baseline_markdown",
    "render_comparison",
    "render_run",
    "run_to_dict",
    "run_to_json",
    "summary_line",
]
