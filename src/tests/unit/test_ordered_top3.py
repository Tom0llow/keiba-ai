"""Tests for the joint distribution of the first three horses."""

import numpy as np
import pytest

from models.probability.ordered_top3 import combine_stages, top3_marginals
from models.probability.plackett_luce import top3_order_probabilities


def test_three_horses_match_a_calculation_by_hand() -> None:
    win = np.array([0.5, 0.3, 0.2])
    # Behind horse 0 the second is horse 1 with odds 3:1; the diagonal is never read.
    second = np.log(np.array([[np.nan, 3.0, 1.0], [1.0, np.nan, 1.0], [4.0, 1.0, np.nan]]))
    orders = combine_stages(win, second, np.array([5.0, -5.0, 0.0]))

    expected = {
        (0, 1): 0.375,
        (0, 2): 0.125,
        (1, 0): 0.15,
        (1, 2): 0.15,
        (2, 0): 0.16,
        (2, 1): 0.04,
    }
    for (first, behind), probability in expected.items():
        third = 3 - first - behind
        assert orders.exacta[first, behind] == pytest.approx(probability)
        # Only one horse is left for third, whatever its score.
        assert orders.trifecta[first, behind, third] == pytest.approx(probability)
    assert orders.quinella[0, 1] == orders.quinella[1, 0] == pytest.approx(0.525)
    assert orders.wide[0, 2] == pytest.approx(1)
    assert orders.trio[2, 0, 1] == pytest.approx(1)


def test_the_third_place_leaves_out_the_first_two() -> None:
    third = np.log([8.0, 4.0, 2.0, 1.0])
    orders = combine_stages(np.full(4, 0.25), np.zeros((4, 4)), third)
    assert orders.exacta[0, 1] == pytest.approx(1 / 12)
    assert orders.trifecta[0, 1, 2] == pytest.approx(1 / 12 * 2 / 3)
    assert orders.trifecta[3, 2, 0] == pytest.approx(1 / 12 * 8 / 12)


@pytest.mark.parametrize("size", [3, 5, 18])
def test_one_strength_per_horse_reproduces_plackett_luce(size: int) -> None:
    scores = np.random.default_rng(size).normal(0, 1.5, size)
    win = np.exp(scores) / np.exp(scores).sum()
    orders = combine_stages(win, np.broadcast_to(scores, (size, size)), scores)
    expected = top3_order_probabilities(scores)
    for name in ("exacta", "trifecta", "quinella", "wide", "trio"):
        np.testing.assert_allclose(getattr(orders, name), getattr(expected, name), atol=1e-12)


def test_the_distribution_and_its_marginals_are_complete() -> None:
    rng = np.random.default_rng(3)
    win = rng.dirichlet(np.ones(10))
    second = rng.normal(0, 40, (10, 10))
    orders = combine_stages(win, second, rng.normal(0, 40, 10))
    marginals = top3_marginals(orders)

    assert orders.trifecta.sum() == pytest.approx(1, abs=1e-12)
    first, behind, third = np.indices((10, 10, 10))
    repeated = (first == behind) | (first == third) | (behind == third)
    assert np.all(orders.trifecta[repeated] == 0)
    assert np.all(orders.trifecta >= 0)
    np.testing.assert_allclose(marginals.win, win, atol=1e-12)
    assert marginals.top2.sum() == pytest.approx(2)
    assert marginals.top3.sum() == pytest.approx(3)
    upper = np.triu_indices(10, 1)
    assert orders.quinella[upper].sum() == pytest.approx(1)
    assert orders.wide[upper].sum() == pytest.approx(3)


@pytest.mark.parametrize(
    ("win", "second", "third", "message"),
    [
        ([0.5, 0.5], np.zeros((2, 2)), [0, 0], "at least three"),
        ([0.5, 0.3, 0.2], np.zeros((3, 2)), [0, 0, 0], "cover every horse"),
        ([0.5, 0.3, 0.3], np.zeros((3, 3)), [0, 0, 0], "must be a distribution"),
        ([1.2, -0.3, 0.1], np.zeros((3, 3)), [0, 0, 0], "must be a distribution"),
        ([0.5, 0.3, 0.2], np.full((3, 3), np.nan), [0, 0, 0], "must be finite"),
        ([0.5, 0.3, 0.2], np.zeros((3, 3)), [0, np.inf, 0], "must be finite"),
    ],
)
def test_invalid_stages_are_rejected(
    win: list[float], second: np.ndarray, third: list[float], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        combine_stages(np.array(win), second, np.array(third, dtype=np.float64))
