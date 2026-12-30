"""Tests for the money scale and the race floor."""

import numpy as np
import pytest

from models.betting.rule_scale import (
    sided_scale,
    uniform_scale,
    uniform_strength_floor,
    yearly_spending,
)

type Shares = dict[int, list[np.ndarray]]


def _random_shares(seed: int, years: int, races: int) -> Shares:
    rng = np.random.default_rng(seed)
    return {
        2020 + year: [
            rng.dirichlet(np.ones(int(rng.integers(1, 7)) + 1))[:-1] * rng.uniform(0.2, 1)
            for _ in range(int(rng.integers(races // 2, races)))
        ]
        for year in range(years)
    }


def _spent(races: list[np.ndarray], scales: range) -> np.ndarray:
    """Return the yen each scale spends in one year, from a padded table of the races."""
    table = np.zeros((len(races), max(len(race) for race in races)))
    for row, race in enumerate(races):
        table[row, : len(race)] = race
    result = []
    for scale in scales:
        yen = np.floor(scale * table / 100 + 0.5) * 100
        total = yen.sum(axis=1, keepdims=True)
        shrunk = np.floor(yen * 5_000 / np.maximum(total, 1) / 100 + 1e-9) * 100
        result.append(np.where(total > 5_000, shrunk, yen).sum())
    return np.array(result)


@pytest.mark.parametrize("seed", range(4))
def test_the_scale_is_the_largest_integer_that_fits(seed: int) -> None:
    shares = _random_shares(seed, years=3, races=80)
    sided, uniform = sided_scale(shares), uniform_scale(shares)
    scales = range(1, 3 * max(sided, uniform))
    spent = np.stack([_spent(races, scales) for races in shares.values()])
    assert sided == np.flatnonzero(spent.max(axis=0) <= 100_000)[-1] + 1
    assert uniform == np.flatnonzero(spent.sum(axis=0) <= 90_000 * 3)[-1] + 1
    # The largest scales of the range spend more, so nothing beyond it can fit.
    assert spent[:, -1].min() > 100_000


def test_a_larger_scale_may_fit_again_after_a_smaller_one_did_not() -> None:
    # Rounding down under the race limit costs four tickets up to 300 yen, now more, now less.
    large, small = np.array([0.34, 0.29, 0.22, 0.15]), np.array([0.02])
    shares = {2020: [large] * 20 + [small] * 40}
    scale = sided_scale(shares)
    fits = _spent(shares[2020], range(1, 3 * scale)) <= 100_000
    assert scale == np.flatnonzero(fits)[-1] + 1
    # The spending crosses the limit more than once, so a bisection could stop too early.
    assert np.count_nonzero(np.diff(fits)) > 1


def test_spending_rounds_each_ticket_and_limits_each_race() -> None:
    shares = {2020: [np.array([0.01, 0.004]), np.array([0.6, 0.3])], 2021: []}
    # 100 + 0 yen, and 6,000 + 3,000 yen shrunk to 3,300 + 1,600.
    assert yearly_spending(shares, 10_000) == {2020: 100 + 3_300 + 1_600, 2021: 0}


def test_the_floor_is_the_share_of_the_three_hundredth_race_a_year() -> None:
    strengths = np.linspace(0.001, 0.7, 700)
    shares = {
        2020: [np.array([value / 2, value / 2]) for value in strengths[::2]],
        2021: [np.array([value]) for value in strengths[1::2]],
    }
    assert uniform_strength_floor(shares) == pytest.approx(strengths[-600])
    shares[2021] = shares[2021][:249]
    assert uniform_strength_floor(shares) == 0.0
    shares[2021] = [*shares[2021], np.array([0.0001])]
    assert uniform_strength_floor(shares) == pytest.approx(0.0001)


def test_a_limit_that_no_scale_reaches_is_an_error() -> None:
    few = {2020: [np.array([0.1])] * 19}
    with pytest.raises(ValueError, match="no money scale reaches"):
        sided_scale(few)
    with pytest.raises(ValueError, match="at least one year"):
        sided_scale({})
    crowded = {2020: [np.array([0.9])] * 21, 2021: []}
    assert sided_scale(crowded) > 1
