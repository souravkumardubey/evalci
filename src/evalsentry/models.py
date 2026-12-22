"""Result models produced by a run."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from statistics import fmean

from pydantic import JsonValue

from evalsentry.assertions import AssertionResult
from evalsentry.llm.metering import UsageSummary


class TestStatus(StrEnum):
    __test__ = False  # not a pytest test class despite the name

    PASSED = "passed"
    FAILED = "failed"  # the target responded but an assertion did not hold
    ERROR = "error"  # the test could not be evaluated (target error, timeout, ...)


@dataclass(frozen=True, slots=True)
class SampleResult:
    """One call to the target and the assertions evaluated on its output."""

    status: TestStatus
    output: JsonValue = None
    latency_ms: float | None = None
    assertions: tuple[AssertionResult, ...] = ()
    error: str | None = None


@dataclass(frozen=True, slots=True)
class TestResult:
    __test__ = False

    suite: str
    test_id: str
    status: TestStatus
    samples: tuple[SampleResult, ...]
    min_pass_rate: float = 1.0
    # Suite.fingerprint_for(test); None for runs recorded before fingerprints existed.
    fingerprint: str | None = None

    @property
    def passed_samples(self) -> int:
        return sum(1 for s in self.samples if s.status is TestStatus.PASSED)

    @property
    def pass_rate(self) -> float:
        return self.passed_samples / len(self.samples) if self.samples else 0.0

    @property
    def mean_score(self) -> float | None:
        """Mean of all graded assertion scores (e.g. llm_judge) across samples."""
        scores = [a.score for s in self.samples for a in s.assertions if a.score is not None]
        return fmean(scores) if scores else None

    @property
    def mean_latency_ms(self) -> float | None:
        latencies = [s.latency_ms for s in self.samples if s.latency_ms is not None]
        return fmean(latencies) if latencies else None


def aggregate_status(samples: Sequence[SampleResult], min_pass_rate: float) -> TestStatus:
    """Combine sample outcomes into a test outcome.

    Any errored sample makes the test an error: an infrastructure problem must
    not be hidden behind a pass rate. Otherwise the test passes when enough
    samples passed.
    """
    if any(s.status is TestStatus.ERROR for s in samples):
        return TestStatus.ERROR
    passed = sum(1 for s in samples if s.status is TestStatus.PASSED)
    return TestStatus.PASSED if passed / len(samples) >= min_pass_rate else TestStatus.FAILED


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    started_at: datetime
    finished_at: datetime
    results: tuple[TestResult, ...]
    # Model calls made by assertions (e.g. LLM judges) during the run.
    usage: UsageSummary = field(default_factory=UsageSummary)

    def count(self, status: TestStatus) -> int:
        return sum(1 for result in self.results if result.status is status)

    @property
    def ok(self) -> bool:
        return all(result.status is TestStatus.PASSED for result in self.results)

    @property
    def duration_s(self) -> float:
        return (self.finished_at - self.started_at).total_seconds()
