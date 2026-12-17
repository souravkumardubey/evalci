"""Hypothesis tests for comparing pass/fail outcomes between runs."""

from __future__ import annotations

from collections.abc import Sequence
from math import comb

# Probabilities within this relative tolerance of the observed table's are treated
# as equal, so floating-point noise cannot exclude tables that are equally extreme.
_RELATIVE_TOLERANCE = 1e-7


def fisher_exact(a: int, b: int, c: int, d: int) -> float:
    """Two-sided p-value of Fisher's exact test for the 2x2 table [[a, b], [c, d]].

    Rows are runs (base, head) and columns are outcomes (passed, not passed).
    The p-value is the probability, with the margins fixed, of a table at
    least as unlikely as the observed one. Exact for any sample size, unlike
    chi-squared approximations that break down with a handful of samples.
    """
    if min(a, b, c, d) < 0:
        raise ValueError("table counts must be non-negative")

    row1, col1, total = a + b, a + c, a + b + c + d
    if total == 0:
        return 1.0
    denominator = comb(total, col1)

    def probability(x: int) -> float:
        return comb(row1, x) * comb(total - row1, col1 - x) / denominator

    observed = probability(a)
    low, high = max(0, col1 - (total - row1)), min(row1, col1)
    p = sum(
        p_x
        for x in range(low, high + 1)
        if (p_x := probability(x)) <= observed * (1 + _RELATIVE_TOLERANCE)
    )
    return min(1.0, p)


def benjamini_hochberg(p_values: Sequence[float]) -> list[float]:
    """Adjust p-values to control the false discovery rate across many tests.

    Comparing 50 tests at a 5% threshold would flag about 2-3 by chance
    alone. Rejecting where the adjusted p-value is below alpha keeps the
    expected share of false alarms among flagged tests at most alpha.
    Returns adjusted values in the input order.
    """
    m = len(p_values)
    order = sorted(range(m), key=lambda i: p_values[i])
    adjusted = [0.0] * m
    running_min = 1.0
    for rank in range(m, 0, -1):
        index = order[rank - 1]
        running_min = min(running_min, p_values[index] * m / rank)
        adjusted[index] = running_min
    return adjusted
