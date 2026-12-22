import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from evalsentry.assertions import AssertionResult
from evalsentry.errors import StorageError
from evalsentry.llm import Usage
from evalsentry.llm.metering import UsageSummary
from evalsentry.models import RunResult, SampleResult, TestResult, TestStatus
from evalsentry.storage import RunStore
from evalsentry.storage.sqlite import SCHEMA_VERSION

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
                min_pass_rate=0.5,
                fingerprint="abc123",
                samples=(
                    SampleResult(
                        status=TestStatus.FAILED,
                        output={"reply": "hi", "scores": [1, 2.5]},
                        latency_ms=12.5,
                        assertions=(
                            AssertionResult(type="llm_judge", passed=False, message="no", score=2),
                        ),
                    ),
                    SampleResult(status=TestStatus.FAILED, output="again", latency_ms=9.0),
                ),
            ),
            TestResult(
                suite="bot",
                test_id="a_second",
                status=TestStatus.PASSED,
                samples=(SampleResult(status=TestStatus.PASSED, output="ok"),),
            ),
            TestResult(
                suite="bot",
                test_id="err",
                status=TestStatus.ERROR,
                samples=(SampleResult(status=TestStatus.ERROR, error="timed out"),),
            ),
        ),
        usage=UsageSummary(
            calls=3, cache_hits=1, usage=Usage(100, 20, 50), cost_usd=0.25, unpriced_calls=0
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
    assert summaries[0].cost_usd == 0.25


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
    path = tmp_path / "nested" / ".evalsentry" / "evalsentry.db"
    RunStore(path).close()

    assert path.exists()


V1_SCHEMA_AND_ROW = """
CREATE TABLE runs (id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT NOT NULL,
                   git_sha TEXT, git_branch TEXT);
CREATE INDEX runs_started_at ON runs (started_at);
CREATE TABLE results (run_id TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
                      position INTEGER NOT NULL, suite TEXT NOT NULL, test_id TEXT NOT NULL,
                      status TEXT NOT NULL, output TEXT, latency_ms REAL, error TEXT,
                      assertions TEXT NOT NULL, PRIMARY KEY (run_id, suite, test_id));
INSERT INTO runs VALUES ('old', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:01+00:00',
                         'abc', 'main');
INSERT INTO results VALUES ('old', 0, 'bot', 'greets', 'failed', '"hi"', 5.0, NULL,
                            '[{"type": "contains", "passed": false, "message": "nope"}]');
PRAGMA user_version = 1;
"""


def test_v1_database_is_migrated_with_results_as_single_samples(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(V1_SCHEMA_AND_ROW)

    with RunStore(path) as store:
        run = store.load_run("old")
        store.save_run(_run("new"))  # the migrated schema accepts new runs

    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
    (result,) = run.results
    assert (result.test_id, result.status, result.min_pass_rate, result.fingerprint) == (
        "greets",
        TestStatus.FAILED,
        1.0,
        None,
    )
    assert result.samples == (
        SampleResult(
            status=TestStatus.FAILED,
            output="hi",
            latency_ms=5.0,
            assertions=(AssertionResult(type="contains", passed=False, message="nope"),),
        ),
    )
    assert run.usage == UsageSummary()


def _store_with_history(path: Path) -> RunStore:
    store = RunStore(path)
    store.save_run(_run("aaaa1111"), git_sha="c0ffee01", git_branch="main")
    store.save_run(
        _run("aaaa2222", started_at=T0 + timedelta(hours=1)), git_sha="c0ffee02", git_branch="main"
    )
    store.save_run(
        _run("bbbb3333", started_at=T0 + timedelta(hours=2)), git_sha="deadbeef", git_branch="feat"
    )
    return store


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("aaaa1111", "aaaa1111"),  # full run id
        ("bbbb", "bbbb3333"),  # unique run id prefix
        ("main", "aaaa2222"),  # branch -> latest run on it
        ("c0ffee01", "aaaa1111"),  # commit sha
        ("dead", "bbbb3333"),  # commit sha prefix
    ],
)
def test_resolve_run_by_id_branch_or_commit(tmp_path: Path, ref: str, expected: str) -> None:
    with _store_with_history(tmp_path / "db.sqlite") as store:
        assert store.resolve_run(ref) == expected


@pytest.mark.parametrize(
    ("ref", "error"),
    [
        ("aaaa", "ambiguous"),
        ("nope", "no recorded run matches 'nope'"),
        ("dea", "no recorded run matches"),  # too short to be treated as a prefix
        ("c0ffee%", "no recorded run matches"),  # LIKE wildcards are matched literally
    ],
)
def test_resolve_run_errors(tmp_path: Path, ref: str, error: str) -> None:
    with (
        _store_with_history(tmp_path / "db.sqlite") as store,
        pytest.raises(StorageError, match=error),
    ):
        store.resolve_run(ref)
