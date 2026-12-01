"""Tests for race-local joint Kelly sizing."""

from __future__ import annotations

from itertools import permutations

import numpy as np
import pytest

from models.betting.joint_kelly import (
    RaceOutcomeDistribution,
    check_joint_kelly_kkt,
    outcome_payout_multipliers,
    outcome_probability,
    solve_joint_kelly,
)


def test_single_bet_matches_the_independent_kelly_fraction() -> None:
    distribution = _distribution((0.2, 0.5, 0.3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(1,),
        payout_multipliers=(6.0,),
    )

    (fraction,) = solve_joint_kelly(distribution, payouts)

    assert fraction == pytest.approx((0.2 * 6.0 - 1.0) / (6.0 - 1.0), abs=1e-9)
    check_joint_kelly_kkt(distribution, payouts, [fraction])


def test_mutually_exclusive_win_bets_meet_kkt_and_beat_a_grid() -> None:
    distribution = _distribution((0.6, 0.3, 0.1))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02"),
        top_ns=(1, 1),
        payout_multipliers=(2.2, 3.5),
    )

    fractions = solve_joint_kelly(distribution, payouts)

    check_joint_kelly_kkt(distribution, payouts, fractions)
    optimum = _log_growth(distribution, payouts, fractions)
    grid_best = max(
        _log_growth(distribution, payouts, np.asarray((first, second)))
        for first in np.arange(0.0, 1.01, 0.05)
        for second in np.arange(0.0, 1.0 - first + 1e-12, 0.05)
    )
    assert optimum >= grid_best - 1e-12


def test_same_horse_win_and_place_allocation_is_less_than_independent_sum() -> None:
    distribution = _distribution((0.2, 0.5, 0.3), place_top_n=2)
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "01"),
        top_ns=(1, 2),
        payout_multipliers=(6.0, 1.9),
    )

    fractions = solve_joint_kelly(distribution, payouts)

    check_joint_kelly_kkt(distribution, payouts, fractions)
    independent_sum = (0.2 * 6.0 - 1.0) / 5.0 + (0.6 * 1.9 - 1.0) / 0.9
    assert float(np.sum(fractions)) < independent_sum
    optimum = _log_growth(distribution, payouts, fractions)
    grid_best = max(
        _log_growth(distribution, payouts, np.asarray((first, second)))
        for first in np.arange(0.0, 1.01, 0.01)
        for second in np.arange(0.0, 1.0 - first + 1e-12, 0.01)
    )
    assert optimum >= grid_best - 1e-12


def test_all_outcomes_covered_by_win_bets_can_use_no_cash() -> None:
    distribution = _distribution((1 / 3, 1 / 3, 1 / 3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02", "03"),
        top_ns=(1, 1, 1),
        payout_multipliers=(4.0, 4.0, 4.0),
    )

    fractions = solve_joint_kelly(distribution, payouts)

    assert float(np.sum(fractions)) == pytest.approx(1.0, abs=1e-9)
    check_joint_kelly_kkt(distribution, payouts, fractions)
    optimum = _log_growth(distribution, payouts, fractions)
    grid_best = max(
        _log_growth(distribution, payouts, np.asarray((first, second, third)))
        for first in np.arange(0.0, 1.01, 0.05)
        for second in np.arange(0.0, 1.0 - first + 1e-12, 0.05)
        for third in np.arange(0.0, 1.0 - first - second + 1e-12, 0.05)
    )
    assert optimum >= grid_best - 1e-12


def test_zero_win_probability_bet_receives_no_allocation() -> None:
    distribution = _distribution((0.0, 0.5, 0.5))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02"),
        top_ns=(1, 1),
        payout_multipliers=(10.0, 3.0),
    )

    fractions = solve_joint_kelly(distribution, payouts)

    assert fractions[0] == 0.0
    check_joint_kelly_kkt(distribution, payouts, fractions)


def test_outcome_probability_and_payouts_honor_the_place_top_count() -> None:
    distribution = _distribution((0.2, 0.5, 0.3), place_top_n=2)
    top_two_payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(2,),
        payout_multipliers=(2.0,),
    )
    top_three_payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(3,),
        payout_multipliers=(2.0,),
    )

    assert outcome_probability(distribution, "01", top_n=2) == pytest.approx(0.6)
    assert outcome_probability(distribution, "01", top_n=3) == pytest.approx(1.0)
    assert float(np.sum(distribution.trifecta[top_two_payouts[..., 0] > 0.0])) == pytest.approx(0.6)
    assert float(np.sum(distribution.trifecta[top_three_payouts[..., 0] > 0.0])) == pytest.approx(
        1.0
    )


def test_solver_raises_when_the_iteration_limit_is_reached() -> None:
    distribution = _distribution((0.2, 0.5, 0.3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(1,),
        payout_multipliers=(6.0,),
    )

    with pytest.raises(RuntimeError, match="did not converge"):
        solve_joint_kelly(distribution, payouts, max_iterations=1)


def test_kkt_check_rejects_a_nonoptimal_fraction() -> None:
    distribution = _distribution((0.2, 0.5, 0.3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(1,),
        payout_multipliers=(6.0,),
    )

    with pytest.raises(ValueError, match="KKT"):
        check_joint_kelly_kkt(distribution, payouts, [0.0])


@pytest.mark.parametrize(
    ("invalid_case", "message"),
    [
        ("duplicate_horse", "duplicates"),
        ("invalid_horse", "two-digit strings"),
        ("too_few_horses", "at least three horses"),
        ("shape", "shape must match"),
        ("nan", "only finite values"),
        ("negative", "must not be negative"),
        ("sum", "must sum to one"),
        ("repeated_outcome", "repeated horses"),
        ("place_top_n", "must be 2 or 3"),
    ],
)
def test_distribution_rejects_invalid_outcomes(invalid_case: str, message: str) -> None:
    horse_numbers, trifecta, place_top_n = _invalid_distribution_input(invalid_case)

    with pytest.raises(ValueError, match=message):
        RaceOutcomeDistribution(
            horse_numbers=horse_numbers,
            trifecta=trifecta,
            place_top_n=place_top_n,  # type: ignore[arg-type]
        )


def _distribution(
    first_probabilities: tuple[float, float, float], *, place_top_n: int = 3
) -> RaceOutcomeDistribution:
    return RaceOutcomeDistribution(
        horse_numbers=("01", "02", "03"),
        trifecta=_trifecta(first_probabilities),
        place_top_n=place_top_n,  # type: ignore[arg-type]
    )


def _trifecta(first_probabilities: tuple[float, float, float]) -> np.ndarray:
    trifecta = np.zeros((3, 3, 3))
    for first, probability in enumerate(first_probabilities):
        for second, third in permutations(set(range(3)) - {first}):
            trifecta[first, second, third] = probability / 2.0
    return trifecta


def _invalid_distribution_input(invalid_case: str) -> tuple[tuple[str, ...], np.ndarray, int]:
    horse_numbers = ("01", "02", "03")
    if invalid_case == "duplicate_horse":
        return ("01", "01", "03"), _trifecta((0.2, 0.5, 0.3)), 3
    if invalid_case == "invalid_horse":
        return ("1", "02", "03"), _trifecta((0.2, 0.5, 0.3)), 3
    if invalid_case == "too_few_horses":
        return ("01", "02"), np.zeros((2, 2, 2)), 3
    if invalid_case == "shape":
        return horse_numbers, np.zeros((2, 2, 2)), 3
    if invalid_case == "nan":
        return horse_numbers, _nan_trifecta(), 3
    if invalid_case == "negative":
        return horse_numbers, _negative_trifecta(), 3
    if invalid_case == "sum":
        return horse_numbers, np.zeros((3, 3, 3)), 3
    if invalid_case == "repeated_outcome":
        return horse_numbers, _repeated_horse_trifecta(), 3
    if invalid_case == "place_top_n":
        return horse_numbers, _trifecta((0.2, 0.5, 0.3)), 1
    raise AssertionError(f"unexpected invalid case: {invalid_case}")


def _nan_trifecta() -> np.ndarray:
    trifecta = _trifecta((0.2, 0.5, 0.3))
    trifecta[0, 1, 2] = np.nan
    return trifecta


def _negative_trifecta() -> np.ndarray:
    trifecta = _trifecta((0.2, 0.5, 0.3))
    trifecta[0, 1, 2] = -0.1
    trifecta[0, 2, 1] = 0.3
    return trifecta


def _repeated_horse_trifecta() -> np.ndarray:
    trifecta = np.zeros((3, 3, 3))
    trifecta[0, 0, 1] = 1.0
    return trifecta


def _log_growth(
    distribution: RaceOutcomeDistribution, payouts: np.ndarray, fractions: np.ndarray
) -> float:
    wealth = 1.0 - float(np.sum(fractions)) + payouts @ fractions
    positive = distribution.trifecta > 0.0
    if np.any(wealth[positive] <= 0.0):
        return float("-inf")
    return float(np.sum(distribution.trifecta[positive] * np.log(wealth[positive])))
