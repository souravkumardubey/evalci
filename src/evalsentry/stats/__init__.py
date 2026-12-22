"""Statistics for deciding whether a change between runs is real or noise."""

from evalsentry.stats.bootstrap import Interval, paired_bootstrap_ci
from evalsentry.stats.significance import benjamini_hochberg, fisher_exact

__all__ = [
    "Interval",
    "benjamini_hochberg",
    "fisher_exact",
    "paired_bootstrap_ci",
]
