import pytest

from evalsentry.stats import paired_bootstrap_ci


def test_interval_contains_estimate_and_detects_consistent_drop() -> None:
    differences = [-0.2, -0.4, -0.2, 0.0, -0.6, -0.2, -0.4, -0.2]

    interval = paired_bootstrap_ci(differences)

    assert interval is not None
    assert interval.estimate == pytest.approx(-0.275)
    assert interval.low <= interval.estimate <= interval.high
    assert interval.high < 0
    assert interval.excludes_zero


def test_noise_around_zero_is_not_significant() -> None:
    interval = paired_bootstrap_ci([0.2, -0.2, 0.4, -0.4, 0.0, 0.2, -0.2, 0.0])

    assert interval is not None
    assert not interval.excludes_zero


def test_same_seed_gives_identical_intervals_and_more_confidence_is_wider() -> None:
    differences = [0.1, -0.3, 0.2, -0.1, -0.2, 0.0]

    first = paired_bootstrap_ci(differences, seed=7)
    again = paired_bootstrap_ci(differences, seed=7)
    wider = paired_bootstrap_ci(differences, seed=7, confidence=0.99)

    assert first == again
    assert first is not None
    assert wider is not None
    assert wider.high - wider.low > first.high - first.low


@pytest.mark.parametrize("differences", [[], [0.5]])
def test_fewer_than_two_tests_gives_no_interval(differences: list[float]) -> None:
    assert paired_bootstrap_ci(differences) is None


def test_invalid_arguments_are_rejected() -> None:
    with pytest.raises(ValueError, match="confidence"):
        paired_bootstrap_ci([0.1, 0.2], confidence=1.0)
    with pytest.raises(ValueError, match="resamples"):
        paired_bootstrap_ci([0.1, 0.2], resamples=0)
