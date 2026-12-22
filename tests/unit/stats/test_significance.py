import pytest

from evalsentry.stats import benjamini_hochberg, fisher_exact


@pytest.mark.parametrize(
    ("table", "expected"),
    [
        # Fisher's lady tasting tea; also scipy.stats.fisher_exact.
        ((3, 1, 1, 3), 0.4857142857),
        # scipy.stats.fisher_exact([[8, 2], [1, 5]])
        ((8, 2, 1, 5), 0.0349650350),
        # 5/5 passes in the base run vs 1/5 in head: 12/252 by hand.
        ((5, 0, 1, 4), 12 / 252),
        ((5, 0, 5, 0), 1.0),
        ((0, 0, 0, 0), 1.0),
    ],
)
def test_fisher_exact_matches_reference_values(
    table: tuple[int, int, int, int], expected: float
) -> None:
    assert fisher_exact(*table) == pytest.approx(expected, rel=1e-8)


def test_fisher_exact_is_symmetric_in_rows() -> None:
    assert fisher_exact(5, 0, 1, 4) == pytest.approx(fisher_exact(1, 4, 5, 0))


def test_fisher_exact_rejects_negative_counts() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        fisher_exact(-1, 0, 0, 0)


def test_benjamini_hochberg_matches_r_p_adjust() -> None:
    # R: p.adjust(c(0.01, 0.04, 0.03, 0.005), method = "BH")
    adjusted = benjamini_hochberg([0.01, 0.04, 0.03, 0.005])

    assert adjusted == pytest.approx([0.02, 0.04, 0.04, 0.02])


def test_benjamini_hochberg_caps_at_one_and_handles_empty() -> None:
    assert benjamini_hochberg([0.9, 0.8]) == pytest.approx([0.9, 0.9])
    assert benjamini_hochberg([1.0, 1.0, 1.0]) == [1.0, 1.0, 1.0]
    assert benjamini_hochberg([]) == []
