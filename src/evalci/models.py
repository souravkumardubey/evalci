"""Result models produced by a run."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from pydantic import JsonValue

from evalci.assertions import AssertionResult
from evalci.llm.metering import UsageSummary


class TestStatus(StrEnum):
    __test__ = False  # not a pytest test class despite the name

    PASSED = "passed"
    FAILED = "failed"  # the target responded but an assertion did not hold
    ERROR = "error"  # the test could not be evaluated (target error, timeout, ...)


@dataclass(frozen=True, slots=True)
class TestResult:
    __test__ = False

    suite: str
    test_id: str
    status: TestStatus
    output: JsonValue = None
    latency_ms: float | None = None
    assertions: tuple[AssertionResult, ...] = ()
    error: str | None = None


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
