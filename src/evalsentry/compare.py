"""Compare two runs and decide which tests really changed."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from statistics import fmean

from evalsentry.models import RunResult, TestResult, TestStatus
from evalsentry.stats import Interval, benjamini_hochberg, fisher_exact, paired_bootstrap_ci
from evalsentry.stats.bootstrap import DEFAULT_SEED

DEFAULT_ALPHA = 0.05


class Change(StrEnum):
    REGRESSED = "regressed"
    IMPROVED = "improved"
    UNCHANGED = "unchanged"  # no statistically significant difference
    ADDED = "added"  # only in head
    REMOVED = "removed"  # only in base
    DEFINITION_CHANGED = "definition_changed"  # the test itself was edited
    ERRORED = "errored"  # one side errored, so the outcomes are not comparable


COMPARABLE = frozenset({Change.REGRESSED, Change.IMPROVED, Change.UNCHANGED})


@dataclass(frozen=True, slots=True)
class TestComparison:
    __test__ = False  # not a pytest test class despite the name

    suite: str
    test_id: str
    change: Change
    base: TestResult | None
    head: TestResult | None
    p_value: float | None = None
    # Benjamini-Hochberg adjusted p-value; significance is decided on this one.
    adjusted_p: float | None = None
    # A pass/fail flip between single-sample runs: reported, but not statistically backed.
    unverified: bool = False

    @property
    def pass_rate_delta(self) -> float | None:
        if self.base is None or self.head is None:
            return None
        return self.head.pass_rate - self.base.pass_rate

    @property
    def score_delta(self) -> float | None:
        if self.base is None or self.head is None:
            return None
        base, head = self.base.mean_score, self.head.mean_score
        return None if base is None or head is None else head - base


@dataclass(frozen=True, slots=True)
class MetricChange:
    """A suite-level metric in both runs, averaged over the tests compared."""

    base: float
    head: float
    tests: int
    # Paired bootstrap interval for head - base; None with fewer than two tests.
    interval: Interval | None

    @property
    def delta(self) -> float:
        return self.head - self.base

    @property
    def significant(self) -> bool:
        return self.interval is not None and self.interval.excludes_zero


@dataclass(frozen=True, slots=True)
class Comparison:
    base_run_id: str
    head_run_id: str
    alpha: float
    tests: tuple[TestComparison, ...]
    pass_rate: MetricChange | None = None
    # Mean graded score (e.g. llm_judge), over tests with scores in both runs.
    score: MetricChange | None = None
    base_cost_usd: float = 0.0
    head_cost_usd: float = 0.0

    def by_change(self, change: Change) -> list[TestComparison]:
        return [t for t in self.tests if t.change is change]

    @property
    def has_regressions(self) -> bool:
        return any(t.change is Change.REGRESSED for t in self.tests)

    @property
    def has_errors(self) -> bool:
        return any(t.change is Change.ERRORED for t in self.tests)

    @property
    def has_drop(self) -> bool:
        """Any comparable test with a lower pass rate, significant or not."""
        return any(t.change in COMPARABLE and (t.pass_rate_delta or 0) < 0 for t in self.tests)


def compare_runs(
    base: RunResult, head: RunResult, *, alpha: float = DEFAULT_ALPHA, seed: int = DEFAULT_SEED
) -> Comparison:
    """Match tests by suite and id and classify how each one changed.

    For each test present in both runs with an unchanged definition, a
    two-sided Fisher exact test compares passing vs. non-passing samples.
    p-values are adjusted with Benjamini-Hochberg across all such tests, and
    a test counts as regressed or improved only when its adjusted p-value is
    below ``alpha``. Tests with a single sample on both sides cannot reach
    significance; a pass/fail flip between them is reported as an
    *unverified* regression or improvement instead.

    Suite-level pass rate and score changes are summarised over comparable
    tests with a paired bootstrap confidence interval at ``1 - alpha``.
    """
    if not 0 < alpha < 1:
        raise ValueError("alpha must be between 0 and 1")

    base_by_key = {(r.suite, r.test_id): r for r in base.results}
    head_keys = {(r.suite, r.test_id) for r in head.results}

    classified: list[TestComparison] = []
    for result in head.results:
        previous = base_by_key.get((result.suite, result.test_id))
        classified.append(_classify(previous, result))
    classified += [
        TestComparison(r.suite, r.test_id, Change.REMOVED, base=r, head=None)
        for r in base.results
        if (r.suite, r.test_id) not in head_keys
    ]

    tests = _apply_significance(classified, alpha)
    matched = [(t.base, t.head) for t in tests if t.change in COMPARABLE and t.base and t.head]
    pass_rates = [(b.pass_rate, h.pass_rate) for b, h in matched]
    scores: list[tuple[float, float]] = []
    for b, h in matched:
        if b.mean_score is not None and h.mean_score is not None:
            scores.append((b.mean_score, h.mean_score))
    return Comparison(
        base_run_id=base.run_id,
        head_run_id=head.run_id,
        alpha=alpha,
        tests=tuple(tests),
        pass_rate=_metric_change(pass_rates, alpha, seed),
        score=_metric_change(scores, alpha, seed),
        base_cost_usd=base.usage.cost_usd,
        head_cost_usd=head.usage.cost_usd,
    )


def _metric_change(
    pairs: list[tuple[float, float]], alpha: float, seed: int
) -> MetricChange | None:
    if not pairs:
        return None
    return MetricChange(
        base=fmean(b for b, _ in pairs),
        head=fmean(h for _, h in pairs),
        tests=len(pairs),
        interval=paired_bootstrap_ci([h - b for b, h in pairs], confidence=1 - alpha, seed=seed),
    )


def _classify(base: TestResult | None, head: TestResult) -> TestComparison:
    unchanged = TestComparison(head.suite, head.test_id, Change.UNCHANGED, base, head)
    if base is None:
        return replace(unchanged, change=Change.ADDED)
    if TestStatus.ERROR in (base.status, head.status):
        return replace(unchanged, change=Change.ERRORED)
    if base.fingerprint and head.fingerprint and base.fingerprint != head.fingerprint:
        return replace(unchanged, change=Change.DEFINITION_CHANGED)

    if len(base.samples) == 1 and len(head.samples) == 1:
        if base.passed_samples == head.passed_samples:
            return unchanged
        flipped = Change.IMPROVED if head.passed_samples else Change.REGRESSED
        return replace(unchanged, change=flipped, unverified=True)

    p_value = fisher_exact(
        base.passed_samples,
        len(base.samples) - base.passed_samples,
        head.passed_samples,
        len(head.samples) - head.passed_samples,
    )
    return replace(unchanged, p_value=p_value)


def _apply_significance(tests: list[TestComparison], alpha: float) -> list[TestComparison]:
    tested = [i for i, t in enumerate(tests) if t.p_value is not None]
    adjusted = benjamini_hochberg([tests[i].p_value or 0.0 for i in tested])

    result = list(tests)
    for index, adjusted_p in zip(tested, adjusted, strict=True):
        test = tests[index]
        change = Change.UNCHANGED
        if adjusted_p < alpha:
            delta = test.pass_rate_delta or 0.0
            change = Change.REGRESSED if delta < 0 else Change.IMPROVED
        result[index] = replace(test, change=change, adjusted_p=adjusted_p)
    return result
