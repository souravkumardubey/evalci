"""SQLite persistence for run results.

The schema is versioned with ``PRAGMA user_version`` so later releases can
migrate existing databases in place.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Self

from evalci.assertions import AssertionResult
from evalci.errors import StorageError
from evalci.models import RunResult, TestResult, TestStatus

DEFAULT_DB_PATH = Path(".evalci") / "evalci.db"
SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE runs (
    id           TEXT PRIMARY KEY,
    started_at   TEXT NOT NULL,
    finished_at  TEXT NOT NULL,
    git_sha      TEXT,
    git_branch   TEXT
);
CREATE INDEX runs_started_at ON runs (started_at);

CREATE TABLE results (
    run_id      TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    suite       TEXT NOT NULL,
    test_id     TEXT NOT NULL,
    status      TEXT NOT NULL,
    output      TEXT,
    latency_ms  REAL,
    error       TEXT,
    assertions  TEXT NOT NULL,
    PRIMARY KEY (run_id, suite, test_id)
);
"""


@dataclass(frozen=True, slots=True)
class RunSummary:
    run_id: str
    started_at: datetime
    git_sha: str | None
    git_branch: str | None
    passed: int
    failed: int
    errored: int


class RunStore:
    def __init__(self, path: Path = DEFAULT_DB_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        try:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._migrate()
        except BaseException:
            self._conn.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    def save_run(
        self, run: RunResult, *, git_sha: str | None = None, git_branch: str | None = None
    ) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO runs (id, started_at, finished_at, git_sha, git_branch) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    run.run_id,
                    run.started_at.isoformat(),
                    run.finished_at.isoformat(),
                    git_sha,
                    git_branch,
                ),
            )
            self._conn.executemany(
                "INSERT INTO results (run_id, position, suite, test_id, status, output, "
                "latency_ms, error, assertions) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        run.run_id,
                        position,
                        r.suite,
                        r.test_id,
                        r.status.value,
                        json.dumps(r.output),
                        r.latency_ms,
                        r.error,
                        json.dumps([asdict(a) for a in r.assertions]),
                    )
                    for position, r in enumerate(run.results)
                ],
            )

    def load_run(self, run_id: str) -> RunResult:
        row = self._conn.execute(
            "SELECT started_at, finished_at FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise StorageError(f"run {run_id!r} not found")

        rows = self._conn.execute(
            "SELECT suite, test_id, status, output, latency_ms, error, assertions "
            "FROM results WHERE run_id = ? ORDER BY position",
            (run_id,),
        ).fetchall()
        return RunResult(
            run_id=run_id,
            started_at=datetime.fromisoformat(row[0]),
            finished_at=datetime.fromisoformat(row[1]),
            results=tuple(
                TestResult(
                    suite=suite,
                    test_id=test_id,
                    status=TestStatus(status),
                    output=json.loads(output),
                    latency_ms=latency_ms,
                    error=error,
                    assertions=tuple(AssertionResult(**a) for a in json.loads(assertions)),
                )
                for suite, test_id, status, output, latency_ms, error, assertions in rows
            ),
        )

    def list_runs(self, limit: int = 20) -> list[RunSummary]:
        rows = self._conn.execute(
            """
            SELECT r.id, r.started_at, r.git_sha, r.git_branch,
                   SUM(res.status = 'passed'), SUM(res.status = 'failed'),
                   SUM(res.status = 'error')
            FROM runs r JOIN results res ON res.run_id = r.id
            GROUP BY r.id
            ORDER BY r.started_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            RunSummary(
                run_id=run_id,
                started_at=datetime.fromisoformat(started_at),
                git_sha=git_sha,
                git_branch=git_branch,
                passed=passed,
                failed=failed,
                errored=errored,
            )
            for run_id, started_at, git_sha, git_branch, passed, failed, errored in rows
        ]

    def _migrate(self) -> None:
        (version,) = self._conn.execute("PRAGMA user_version").fetchone()
        if version > SCHEMA_VERSION:
            raise StorageError(
                f"results database uses schema v{version}, but this evalci supports up to "
                f"v{SCHEMA_VERSION}; upgrade evalci"
            )
        if version == 0:
            # One explicit transaction: a crash cannot leave a half-created schema.
            self._conn.executescript(
                f"BEGIN;\n{_SCHEMA}\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;"
            )
