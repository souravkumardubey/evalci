import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evalci import __version__
from evalci.cli import ExitCode, app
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
