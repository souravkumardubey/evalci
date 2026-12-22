"""SQLite persistence for run results.

The schema is versioned with ``PRAGMA user_version``. Each entry in
``_MIGRATIONS`` moves a database one version forward; new databases are
created by applying all of them, so the upgrade path is exercised on every
fresh install.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from evalsentry.assertions import AssertionResult
from evalsentry.errors import StorageError
from evalsentry.llm import Usage
from evalsentry.llm.metering import UsageSummary
from evalsentry.models import RunResult, SampleResult, TestResult, TestStatus

DEFAULT_DB_PATH = Path(".evalsentry") / "evalsentry.db"
# Shortest run id or commit sha prefix accepted, to avoid accidental matches.
_MIN_PREFIX = 4

_V1 = """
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

# v2: tests can have several samples, and runs record model usage and cost.
# Existing results become sample 0 of their test.
_V1_TO_V2 = """
ALTER TABLE runs ADD COLUMN cost_usd REAL NOT NULL DEFAULT 0;
ALTER TABLE runs ADD COLUMN usage TEXT;

CREATE TABLE results_v2 (
    run_id         TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
    position       INTEGER NOT NULL,
    suite          TEXT NOT NULL,
    test_id        TEXT NOT NULL,
    status         TEXT NOT NULL,
    min_pass_rate  REAL NOT NULL DEFAULT 1.0,
    PRIMARY KEY (run_id, suite, test_id)
);
INSERT INTO results_v2 (run_id, position, suite, test_id, status)
    SELECT run_id, position, suite, test_id, status FROM results;

CREATE TABLE samples (
    run_id        TEXT NOT NULL,
    suite         TEXT NOT NULL,
    test_id       TEXT NOT NULL,
    sample_index  INTEGER NOT NULL,
    status        TEXT NOT NULL,
    output        TEXT,
    latency_ms    REAL,
    error         TEXT,
    assertions    TEXT NOT NULL,
    PRIMARY KEY (run_id, suite, test_id, sample_index),
    FOREIGN KEY (run_id, suite, test_id)
        REFERENCES results (run_id, suite, test_id) ON DELETE CASCADE
);
INSERT INTO samples
    SELECT run_id, suite, test_id, 0, status, output, latency_ms, error, assertions
    FROM results;

DROP TABLE results;
ALTER TABLE results_v2 RENAME TO results;
"""

# v3: a fingerprint of each test's definition, so comparisons skip edited tests.
_V2_TO_V3 = "ALTER TABLE results ADD COLUMN fingerprint TEXT;"

_MIGRATIONS = (_V1, _V1_TO_V2, _V2_TO_V3)
SCHEMA_VERSION = len(_MIGRATIONS)


@dataclass(frozen=True, slots=True)
class RunSummary:
    run_id: str
    started_at: datetime
    git_sha: str | None
    git_branch: str | None
    passed: int
    failed: int
    errored: int
    cost_usd: float


class RunStore:
    def __init__(self, path: Path = DEFAULT_DB_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        try:
            # Migrations rebuild tables, so foreign keys are enforced only afterwards.
            self._migrate()
            self._conn.execute("PRAGMA foreign_keys = ON")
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
                "INSERT INTO runs (id, started_at, finished_at, git_sha, git_branch, cost_usd, "
                "usage) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    run.run_id,
                    run.started_at.isoformat(),
                    run.finished_at.isoformat(),
                    git_sha,
                    git_branch,
                    run.usage.cost_usd,
                    json.dumps(asdict(run.usage)),
                ),
            )
            self._conn.executemany(
                "INSERT INTO results (run_id, position, suite, test_id, status, min_pass_rate, "
                "fingerprint) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        run.run_id,
                        position,
                        r.suite,
                        r.test_id,
                        r.status.value,
                        r.min_pass_rate,
                        r.fingerprint,
                    )
                    for position, r in enumerate(run.results)
                ],
            )
            self._conn.executemany(
                "INSERT INTO samples (run_id, suite, test_id, sample_index, status, output, "
                "latency_ms, error, assertions) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        run.run_id,
                        r.suite,
                        r.test_id,
                        index,
                        sample.status.value,
                        json.dumps(sample.output),
                        sample.latency_ms,
                        sample.error,
                        json.dumps([asdict(a) for a in sample.assertions]),
                    )
                    for r in run.results
                    for index, sample in enumerate(r.samples)
                ],
            )

    def load_run(self, run_id: str) -> RunResult:
        row = self._conn.execute(
            "SELECT started_at, finished_at, usage FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise StorageError(f"run {run_id!r} not found")
        started_at, finished_at, usage = row

        samples: defaultdict[tuple[str, str], list[SampleResult]] = defaultdict(list)
        for suite, test_id, status, output, latency_ms, error, assertions in self._conn.execute(
            "SELECT suite, test_id, status, output, latency_ms, error, assertions FROM samples "
            "WHERE run_id = ? ORDER BY suite, test_id, sample_index",
            (run_id,),
        ):
            samples[(suite, test_id)].append(
                SampleResult(
                    status=TestStatus(status),
                    output=json.loads(output),
                    latency_ms=latency_ms,
                    error=error,
                    assertions=tuple(AssertionResult(**a) for a in json.loads(assertions)),
                )
            )

        results = self._conn.execute(
            "SELECT suite, test_id, status, min_pass_rate, fingerprint FROM results "
            "WHERE run_id = ? ORDER BY position",
            (run_id,),
        ).fetchall()
        return RunResult(
            run_id=run_id,
            started_at=datetime.fromisoformat(started_at),
            finished_at=datetime.fromisoformat(finished_at),
            results=tuple(
                TestResult(
                    suite=suite,
                    test_id=test_id,
                    status=TestStatus(status),
                    samples=tuple(samples[(suite, test_id)]),
                    min_pass_rate=min_pass_rate,
                    fingerprint=fingerprint,
                )
                for suite, test_id, status, min_pass_rate, fingerprint in results
            ),
            usage=_usage_from_json(usage),
        )

    def resolve_run(self, ref: str) -> str:
        """Find a run id from a reference, trying in order:

        1. a run id or unique run id prefix (at least 4 characters)
        2. a git branch: its most recent run
        3. a git commit sha or sha prefix (at least 4 characters): its most recent run
        """
        if len(ref) >= _MIN_PREFIX:
            ids: list[str] = [
                run_id
                for (run_id,) in self._conn.execute(
                    "SELECT id FROM runs WHERE id LIKE ? ESCAPE '\\' LIMIT 2",
                    (_like_prefix(ref),),
                )
            ]
            if len(ids) == 1:
                return ids[0]
            if len(ids) > 1:
                raise StorageError(f"run id prefix {ref!r} is ambiguous; use more characters")

        row = self._conn.execute(
            "SELECT id FROM runs WHERE git_branch = ? ORDER BY started_at DESC LIMIT 1", (ref,)
        ).fetchone()
        if row is None and len(ref) >= _MIN_PREFIX:
            row = self._conn.execute(
                "SELECT id FROM runs WHERE git_sha LIKE ? ESCAPE '\\' "
                "ORDER BY started_at DESC LIMIT 1",
                (_like_prefix(ref),),
            ).fetchone()
        if row is None:
            raise StorageError(
                f"no recorded run matches {ref!r} (tried run id, branch and commit); "
                "record one with `evalsentry run`"
            )
        run_id: str = row[0]
        return run_id

    def list_runs(self, limit: int = 20) -> list[RunSummary]:
        rows = self._conn.execute(
            """
            SELECT r.id, r.started_at, r.git_sha, r.git_branch,
                   SUM(res.status = 'passed'), SUM(res.status = 'failed'),
                   SUM(res.status = 'error'), r.cost_usd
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
                cost_usd=cost_usd,
            )
            for run_id, started_at, git_sha, git_branch, passed, failed, errored, cost_usd in rows
        ]

    def _migrate(self) -> None:
        (version,) = self._conn.execute("PRAGMA user_version").fetchone()
        if version > SCHEMA_VERSION:
            raise StorageError(
                f"results database uses schema v{version}, but this evalsentry supports up to "
                f"v{SCHEMA_VERSION}; upgrade evalsentry"
            )
        for target in range(version + 1, SCHEMA_VERSION + 1):
            # One transaction per step: a crash cannot leave a half-migrated schema.
            self._conn.executescript(
                f"BEGIN;\n{_MIGRATIONS[target - 1]}\nPRAGMA user_version = {target};\nCOMMIT;"
            )


def _like_prefix(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}%"


def _usage_from_json(raw: str | None) -> UsageSummary:
    if raw is None:  # runs recorded before usage tracking existed
        return UsageSummary()
    data: dict[str, Any] = json.loads(raw)
    return UsageSummary(**{**data, "usage": Usage(**data["usage"])})
