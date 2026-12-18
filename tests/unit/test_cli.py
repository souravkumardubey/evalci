import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evalci import __version__
from evalci.cli import ExitCode, app
from evalci.llm import ChatRequest, ChatResponse, Usage
from evalci.storage import RunStore

APP_SOURCE = """
def reply(message):
    return f"Hello! You said: {message}"
"""

SUITE = """
suite: greeter
target:
  type: python
  function: cli_fake_app:reply
tests:
  - id: echoes
    input: hi
    assert:
      - {type: contains, value: "You said: hi"}
  - id: polite
    input: hi
    assert:
      - {type: contains, value: "%(expected)s"}
"""

runner = CliRunner(env={"COLUMNS": "200"})


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "cli_fake_app.py").write_text(APP_SOURCE)
    (tmp_path / "evals").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "cli_fake_app", raising=False)
    return tmp_path


def _write_suite(project: Path, expected: str) -> None:
    (project / "evals" / "greeter.yaml").write_text(SUITE % {"expected": expected})


def test_passing_run_exits_zero_records_run_and_writes_json(project: Path) -> None:
    _write_suite(project, expected="Hello")

    result = runner.invoke(app, ["run", "--json-out", "out/report.json"])

    assert result.exit_code == ExitCode.OK, result.output
    assert "2 passed" in result.stdout
    with RunStore(project / ".evalci" / "evalci.db") as store:
        assert [s.passed for s in store.list_runs()] == [2]
    report = json.loads((project / "out" / "report.json").read_text())
    assert report["summary"]["passed"] == 2


def test_failing_test_exits_one_and_shows_reason(project: Path) -> None:
    _write_suite(project, expected="Goodbye")

    result = runner.invoke(app, ["run", "--no-store"])

    assert result.exit_code == ExitCode.TESTS_FAILED
    assert "expected output to contain 'Goodbye'" in result.stdout
    assert "1 passed, 1 failed" in result.stdout
    assert not (project / ".evalci").exists()


def test_config_error_exits_two_with_message_on_stderr(project: Path) -> None:
    (project / "evals" / "broken.yaml").write_text("suite: x\ntests: []\n")

    result = runner.invoke(app, ["run"])

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert "error:" in result.stderr
    assert "invalid suite" in result.stderr


def test_version_flag() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == f"evalci {__version__}"


JUDGE_SUITE = """
suite: judged
target:
  type: python
  function: cli_fake_app:reply
judge:
  model: fake-judge
  pricing: {input_per_mtok: 1, output_per_mtok: 1}
tests:
  - id: polite
    input: hi
    assert:
      - {type: llm_judge, rubric: "Greets the user."}
"""


class FakeJudge:
    endpoint = "fake://judge"
    calls = 0

    async def complete(self, request: ChatRequest) -> ChatResponse:
        FakeJudge.calls += 1
        return ChatResponse(
            content='{"reasoning": "greets", "score": 4, "pass": true}',
            model=request.model,
            usage=Usage(input_tokens=600_000, output_tokens=0),
        )

    async def aclose(self) -> None:
        return None


@pytest.fixture
def judge_project(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (project / "evals" / "judged.yaml").write_text(JUDGE_SUITE)
    FakeJudge.calls = 0
    monkeypatch.setattr("evalci.cli.create_judge_client", lambda _: FakeJudge())
    return project


def test_samples_flag_overrides_suite(project: Path) -> None:
    _write_suite(project, expected="Hello")

    result = runner.invoke(app, ["run", "--no-store", "-n", "3", "--json-out", "r.json"])

    assert result.exit_code == ExitCode.OK, result.output
    report = json.loads((project / "r.json").read_text())
    assert [len(r["samples"]) for r in report["results"]] == [3, 3]


def test_judge_responses_are_cached_between_runs(judge_project: Path) -> None:
    first = runner.invoke(app, ["run", "evals/judged.yaml", "--no-store"])
    second = runner.invoke(app, ["run", "evals/judged.yaml", "--no-store"])
    refreshed = runner.invoke(app, ["run", "evals/judged.yaml", "--no-store", "--refresh-cache"])
    uncached = runner.invoke(app, ["run", "evals/judged.yaml", "--no-store", "--no-cache"])

    assert all(r.exit_code == ExitCode.OK for r in (first, second, refreshed, uncached))
    assert "judge: 1 call (0 cached), 600.0k tokens, $0.6000" in first.stdout
    assert "judge: 1 call (1 cached), 0 tokens, $0.0000" in second.stdout
    assert FakeJudge.calls == 3
    assert (judge_project / ".evalci" / "cache.db").exists()


def test_max_cost_turns_unaffordable_judge_calls_into_errors(judge_project: Path) -> None:
    result = runner.invoke(
        app,
        [
            "run",
            "evals/judged.yaml",
            "--no-store",
            "--no-cache",
            "-n",
            "3",
            "-c",
            "1",
            "--max-cost",
            "1",
        ],
    )

    assert result.exit_code == ExitCode.TESTS_FAILED
    assert "budget of $1.00 reached" in result.stdout
    assert FakeJudge.calls == 2


@pytest.mark.parametrize(
    "args",
    [["--no-cache", "--refresh-cache"], ["--max-cost", "0"], ["--samples", "0"]],
)
def test_invalid_flag_combinations_are_usage_errors(project: Path, args: list[str]) -> None:
    _write_suite(project, expected="Hello")

    result = runner.invoke(app, ["run", "--no-store", *args])

    assert result.exit_code == ExitCode.USAGE_ERROR


def test_runs_lists_recorded_runs_newest_first(project: Path) -> None:
    _write_suite(project, expected="Hello")
    runner.invoke(app, ["run"])
    _write_suite(project, expected="Goodbye")
    runner.invoke(app, ["run"])

    result = runner.invoke(app, ["runs"])

    assert result.exit_code == ExitCode.OK, result.output
    with RunStore(project / ".evalci" / "evalci.db") as store:
        newest, oldest = store.list_runs()
    assert result.stdout.index(newest.run_id[:8]) < result.stdout.index(oldest.run_id[:8])
    assert "$0.0000" in result.stdout


def test_runs_without_database_is_a_usage_error_and_creates_nothing(project: Path) -> None:
    result = runner.invoke(app, ["runs"])

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert "no runs recorded yet" in result.stderr
    assert not (project / ".evalci").exists()
