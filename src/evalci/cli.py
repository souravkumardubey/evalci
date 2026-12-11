"""Command-line interface.

Exit codes are part of the public contract so CI can act on them:
0 = every test passed, 1 = at least one test failed or errored,
2 = usage or configuration error.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from enum import IntEnum
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn

from evalci import __version__
from evalci.config import Suite, load_suites
from evalci.errors import ConfigError, StorageError
from evalci.models import RunResult, TestResult
from evalci.reporting import render_run, run_to_json
from evalci.runner import DEFAULT_CONCURRENCY, run_suites
from evalci.storage import DEFAULT_DB_PATH, RunStore


class ExitCode(IntEnum):
    OK = 0
    TESTS_FAILED = 1
    USAGE_ERROR = 2


app = typer.Typer(
    name="evalci",
    help="Regression testing for LLM applications.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"evalci {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_version_callback, is_eager=True, help="Show version and exit."
        ),
    ] = False,
) -> None:
    """Regression testing for LLM applications."""


@app.command()
def run(
    path: Annotated[
        Path, typer.Argument(help="Suite file, or directory searched for *.yaml / *.yml.")
    ] = Path("evals"),
    concurrency: Annotated[
        int, typer.Option("--concurrency", "-c", min=1, help="Maximum tests in flight.")
    ] = DEFAULT_CONCURRENCY,
    db: Annotated[Path, typer.Option(help="SQLite file where runs are recorded.")] = (
        DEFAULT_DB_PATH
    ),
    store: Annotated[bool, typer.Option(help="Record the run in the database.")] = True,
    json_out: Annotated[
        Path | None, typer.Option("--json-out", help="Also write a JSON report to this file.")
    ] = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="List passing tests too.")
    ] = False,
) -> None:
    """Run eval suites and report the results."""
    console = Console()
    err_console = Console(stderr=True)

    # Resolve python targets relative to the project, like pytest's rootdir.
    cwd = str(Path.cwd())
    if cwd not in sys.path:
        sys.path.insert(0, cwd)

    try:
        suites = load_suites(path)
        total = sum(len(suite.tests) for suite in suites)
        result = _run_with_progress(suites, concurrency, total, console)
        if store:
            sha, branch = _git_info()
            with RunStore(db) as run_store:
                run_store.save_run(result, git_sha=sha, git_branch=branch)
    except (ConfigError, StorageError) as exc:
        err_console.print(f"[red]error:[/] {exc}", highlight=False)
        raise typer.Exit(ExitCode.USAGE_ERROR) from None

    render_run(result, console, verbose=verbose)
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(run_to_json(result), encoding="utf-8")

    raise typer.Exit(ExitCode.OK if result.ok else ExitCode.TESTS_FAILED)


def _run_with_progress(
    suites: list[Suite], concurrency: int, total: int, console: Console
) -> RunResult:
    # A live progress bar only makes sense on an interactive terminal; CI logs get the report.
    with Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        console=console,
        transient=True,
        disable=not console.is_terminal,
    ) as progress:
        task = progress.add_task("Running tests", total=total)

        def advance(_: TestResult) -> None:
            progress.advance(task)

        return asyncio.run(run_suites(suites, concurrency=concurrency, on_result=advance))


def _git_info() -> tuple[str | None, str | None]:
    """Best-effort commit sha and branch so stored runs can be matched to commits."""

    def git(*args: str) -> str | None:
        try:
            completed = subprocess.run(
                ["git", *args], capture_output=True, text=True, check=True, timeout=5
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return completed.stdout.strip() or None

    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    return git("rev-parse", "HEAD"), None if branch == "HEAD" else branch
