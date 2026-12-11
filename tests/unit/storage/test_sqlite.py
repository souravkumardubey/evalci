import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from evalci.assertions import AssertionResult
from evalci.errors import StorageError
from evalci.models import RunResult, TestResult, TestStatus
from evalci.storage import RunStore

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _run(run_id: str, started_at: datetime = T0) -> RunResult:
    return RunResult(
        run_id=run_id,
        started_at=started_at,
        finished_at=started_at + timedelta(seconds=3),
        results=(
            TestResult(
                suite="bot",
                test_id="z_first",
                status=TestStatus.FAILED,
                output={"reply": "hi", "scores": [1, 2.5]},
                latency_ms=12.5,
                assertions=(AssertionResult(type="contains", passed=False, message="nope"),),
            ),
            TestResult(suite="bot", test_id="a_second", status=TestStatus.PASSED, output="ok"),
            TestResult(suite="bot", test_id="err", status=TestStatus.ERROR, error="timed out"),
        ),
    )


def test_saved_run_round_trips_with_result_order(tmp_path: Path) -> None:
    run = _run("r1")
    with RunStore(tmp_path / "db.sqlite") as store:
        store.save_run(run)

    with RunStore(tmp_path / "db.sqlite") as store:
        assert store.load_run("r1") == run


def test_list_runs_returns_newest_first_with_status_counts(tmp_path: Path) -> None:
    with RunStore(tmp_path / "db.sqlite") as store:
        store.save_run(_run("old"), git_sha="aaa", git_branch="main")
        store.save_run(_run("new", started_at=T0 + timedelta(hours=1)), git_sha="bbb")

        summaries = store.list_runs()

    assert [(s.run_id, s.git_sha, s.git_branch) for s in summaries] == [
        ("new", "bbb", None),
        ("old", "aaa", "main"),
    ]
    assert (summaries[0].passed, summaries[0].failed, summaries[0].errored) == (1, 1, 1)


def test_loading_unknown_run_raises(tmp_path: Path) -> None:
    with RunStore(tmp_path / "db.sqlite") as store, pytest.raises(StorageError, match="not found"):
        store.load_run("missing")


def test_database_from_newer_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA user_version = 99")

    with pytest.raises(StorageError, match="schema v99"):
        RunStore(path)


def test_parent_directory_is_created(tmp_path: Path) -> None:
    path = tmp_path / "nested" / ".evalci" / "evalci.db"
    RunStore(path).close()

    assert path.exists()
