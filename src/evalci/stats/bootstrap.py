"""Bootstrap confidence intervals for the average change across tests."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

DEFAULT_RESAMPLES = 10_000
DEFAULT_CONFIDENCE = 0.95
DEFAULT_SEED = 0


@dataclass(frozen=True, slots=True)
class Interval:
    """A point estimate with a confidence interval."""

    estimate: float
    low: float
    high: float
    confidence: float

    @property
    def excludes_zero(self) -> bool:
        return self.low > 0 or self.high < 0


def paired_bootstrap_ci(
    differences: Sequence[float],
    *,
    resamples: int = DEFAULT_RESAMPLES,
    confidence: float = DEFAULT_CONFIDENCE,
    seed: int = DEFAULT_SEED,
) -> Interval | None:
    """Percentile bootstrap interval for the mean of per-test differences.

    ``differences`` holds one ``head - base`` value per test, so each test is
    compared with itself: how hard a test is cancels out, which gives much
    narrower intervals than comparing two independent averages. Tests are
    resampled with replacement and the interval is read from the distribution
    of resampled means; no normality assumption is needed.

    Returns None for fewer than two tests, where no interval is meaningful.
    The fixed default seed makes reports reproducible.
    """
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1")
    if resamples < 1:
        raise ValueError("resamples must be at least 1")
    if len(differences) < 2:
        return None

    values = np.asarray(differences, dtype=float)
    rng = np.random.default_rng(seed)
    indices = rng.integers(0, len(values), size=(resamples, len(values)))
    means = values[indices].mean(axis=1)
    tail = (1 - confidence) / 2
    low, high = np.quantile(means, [tail, 1 - tail])
    return Interval(
        estimate=float(values.mean()), low=float(low), high=float(high), confidence=confidence
    )
