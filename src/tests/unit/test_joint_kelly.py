"""Tests for race-local joint Kelly sizing."""

from __future__ import annotations

from itertools import permutations
from math import fsum

import numpy as np
import pytest

from models.betting.joint_kelly import (
    RaceOutcomeDistribution,
    check_joint_kelly_kkt,
    outcome_payout_multipliers,
    outcome_probability,
    solve_joint_kelly,
    solve_outcome_kelly,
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


def test_refinement_finds_the_four_existing_optima_after_one_cover_update() -> None:
    distribution = _distribution((0.2, 0.5, 0.3))
    single_bet_payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(1,),
        payout_multipliers=(6.0,),
    )
    same_horse_payouts = outcome_payout_multipliers(
        RaceOutcomeDistribution(
            horse_numbers=distribution.horse_numbers,
            trifecta=distribution.trifecta,
            place_top_n=2,
        ),
        horse_numbers=("01", "01"),
        top_ns=(1, 2),
        payout_multipliers=(6.0, 1.9),
    )
    mutually_exclusive_payouts = outcome_payout_multipliers(
        _distribution((0.6, 0.3, 0.1)),
        horse_numbers=("01", "02"),
        top_ns=(1, 1),
        payout_multipliers=(2.2, 3.5),
    )
    all_outcomes_payouts = outcome_payout_multipliers(
        _distribution((1 / 3, 1 / 3, 1 / 3)),
        horse_numbers=("01", "02", "03"),
        top_ns=(1, 1, 1),
        payout_multipliers=(4.0, 4.0, 4.0),
    )

    cases = (
        (distribution, single_bet_payouts, (0.04,)),
        (
            RaceOutcomeDistribution(
                horse_numbers=distribution.horse_numbers,
                trifecta=distribution.trifecta,
                place_top_n=2,
            ),
            same_horse_payouts,
            (0.0146341463, 0.1409214090),
        ),
        (
            _distribution((0.6, 0.3, 0.1)),
            mutually_exclusive_payouts,
            (0.425, 0.19),
        ),
        (
            _distribution((1 / 3, 1 / 3, 1 / 3)),
            all_outcomes_payouts,
            (1 / 3, 1 / 3, 1 / 3),
        ),
    )

    for case_distribution, payouts, expected in cases:
        fractions = solve_joint_kelly(case_distribution, payouts, max_iterations=1)

        assert fractions == pytest.approx(expected, abs=1e-7)
        check_joint_kelly_kkt(case_distribution, payouts, fractions)


def test_solver_raises_without_refinement_when_the_cover_limit_is_reached() -> None:
    distribution = _distribution((0.2, 0.5, 0.3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(1,),
        payout_multipliers=(6.0,),
    )

    with pytest.raises(RuntimeError, match="did not converge"):
        solve_joint_kelly(
            distribution,
            payouts,
            max_iterations=1,
            max_refinement_iterations=0,
        )


def test_refinement_removes_a_slowly_decaying_dominated_bet() -> None:
    distribution = _distribution((0.2, 0.5, 0.3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "01"),
        top_ns=(1, 1),
        payout_multipliers=(6.0, 5.999),
    )

    fractions = solve_joint_kelly(distribution, payouts, max_iterations=1)

    assert fractions == pytest.approx((0.04, 0.0), abs=1e-9)
    check_joint_kelly_kkt(distribution, payouts, fractions)


def test_solver_prunes_dominated_bet_before_retaining_tiny_required_cash() -> None:
    rare_uncovered_probability = 1e-13
    distribution = _distribution(
        (
            (1.0 - rare_uncovered_probability) / 2.0,
            (1.0 - rare_uncovered_probability) / 2.0,
            rare_uncovered_probability,
        )
    )
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02", "01"),
        top_ns=(1, 1, 1),
        payout_multipliers=(4.0, 4.0, 3.0),
    )

    fractions = solve_joint_kelly(distribution, payouts)

    assert fractions[2] == 0.0
    assert 0.0 < 1.0 - fsum(float(fraction) for fraction in fractions) < 1e-12
    check_joint_kelly_kkt(distribution, payouts, fractions)


@pytest.mark.parametrize("max_iterations", [1, 50, 2_000])
@pytest.mark.parametrize("rare_uncovered_probability", [1e-9, 1e-14])
def test_refinement_moves_when_tiny_required_cash_dominates_the_curvature(
    max_iterations: int, rare_uncovered_probability: float
) -> None:
    distribution = _distribution(
        (
            (1.0 - rare_uncovered_probability) / 2.0,
            (1.0 - rare_uncovered_probability) / 2.0,
            rare_uncovered_probability,
        )
    )
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02", "01"),
        top_ns=(1, 1, 1),
        payout_multipliers=(2.05, 2.05, 2.05 * (1.0 - 5e-5)),
    )

    fractions = solve_joint_kelly(distribution, payouts, max_iterations=max_iterations)

    assert fractions == pytest.approx((0.5, 0.5, 0.0), abs=1e-6)
    check_joint_kelly_kkt(distribution, payouts, fractions)


@pytest.mark.parametrize("relative_gap", [1e-7, 1e-8, 3e-9])
def test_refinement_moves_weight_off_a_nearly_proportional_copy(relative_gap: float) -> None:
    distribution = _distribution((0.2, 0.5, 0.3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "01"),
        top_ns=(1, 1),
        payout_multipliers=(6.0, 6.0 * (1.0 - relative_gap)),
    )

    fractions = solve_joint_kelly(distribution, payouts, max_iterations=1)

    assert fractions == pytest.approx((0.04, 0.0), abs=1e-9)
    check_joint_kelly_kkt(distribution, payouts, fractions)


@pytest.mark.parametrize("max_iterations", [1, 2, 5, 20, 50, 100])
def test_refinement_gives_tied_horses_equal_optimal_fractions(max_iterations: int) -> None:
    win_probabilities = np.array((0.0248, 0.1905, 0.1905, 0.0476, 0.0998, 0.4266, 0.0202))
    distribution = _distribution_from_win_probabilities(
        tuple(float(value) for value in win_probabilities / win_probabilities.sum())
    )
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("02", "03", "04", "02", "03"),
        top_ns=(1, 1, 2, 2, 2),
        payout_multipliers=(7.9, 7.9, 13.0, 2.4, 2.4),
    )

    fractions = solve_joint_kelly(distribution, payouts, max_iterations=max_iterations)

    check_joint_kelly_kkt(distribution, payouts, fractions)
    assert fractions[0] == pytest.approx(fractions[1], abs=1e-9)
    assert fractions[3] == pytest.approx(fractions[4], abs=1e-9)


def test_refinement_removes_a_weight_residue_below_the_minimum_step() -> None:
    win_probabilities = np.array((0.0387, 0.09, 0.09, 0.0667, 0.3957, 0.1224, 0.1965))
    distribution = _distribution_from_win_probabilities(
        tuple(float(value) for value in win_probabilities / win_probabilities.sum())
    )
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("02", "03", "04", "02", "03"),
        top_ns=(1, 1, 1, 2, 2),
        payout_multipliers=(16.3, 16.3, 23.0, 5.3, 5.3),
    )

    fractions = solve_joint_kelly(distribution, payouts, max_iterations=100)

    check_joint_kelly_kkt(distribution, payouts, fractions)
    assert fractions[0] == pytest.approx(fractions[1], abs=1e-9)
    assert fractions[3] == pytest.approx(fractions[4], abs=1e-9)


def test_refinement_removes_residues_of_symmetric_horses_one_at_a_time() -> None:
    win_probabilities = np.array((0.237351, 0.217881, 0.217881, 0.217881, 0.053954, 0.055051))
    distribution = _distribution_from_win_probabilities(
        tuple(float(value) for value in win_probabilities / win_probabilities.sum())
    )
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("04", "05", "05", "01", "03", "03", "04", "06", "01", "02", "02"),
        top_ns=(1, 1, 2, 2, 2, 1, 2, 1, 1, 1, 2),
        payout_multipliers=(6.7, 22.1, 10.2, 2.6, 3.0, 6.7, 3.0, 25.2, 5.2, 6.7, 3.0),
    )

    fractions = solve_joint_kelly(distribution, payouts, max_iterations=200)

    check_joint_kelly_kkt(distribution, payouts, fractions)
    assert fractions[0] == pytest.approx(fractions[5], abs=1e-9)
    assert fractions[0] == pytest.approx(fractions[9], abs=1e-9)


def test_refinement_skips_candidates_without_positive_wealth() -> None:
    rare_uncovered_probability = 1e-14
    distribution = _distribution(
        (
            (1.0 - rare_uncovered_probability) / 2.0,
            (1.0 - rare_uncovered_probability) / 2.0,
            rare_uncovered_probability,
        )
    )
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02", "01"),
        top_ns=(1, 1, 1),
        payout_multipliers=(2.05, 2.05, 1.5),
    )

    fractions = solve_joint_kelly(distribution, payouts, max_iterations=200)

    assert fractions[2] == 0.0
    check_joint_kelly_kkt(distribution, payouts, fractions)


def test_kkt_check_rejects_a_nonoptimal_allocation_with_tiny_cash() -> None:
    distribution = _distribution((0.5, 0.5 - 1e-16, 1e-16))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02"),
        top_ns=(1, 1),
        payout_multipliers=(2.1, 1.9),
    )

    cash = 1e-13
    # Equalise the two bet gradients with cash fixed at 1e-13. Cash then has
    # g - 1 of about 3.5e-3, far outside the KKT tolerance.
    low, high = 0.3, 0.7
    for _ in range(200):
        middle = (low + high) / 2.0
        first_gradient = 0.5 * 2.1 / (cash + 2.1 * middle)
        second_gradient = (0.5 - 1e-16) * 1.9 / (cash + 1.9 * (1.0 - cash - middle))
        if first_gradient > second_gradient:
            low = middle
        else:
            high = middle
    fractions = [low, 1.0 - cash - low]

    with pytest.raises(ValueError, match="KKT"):
        check_joint_kelly_kkt(distribution, payouts, fractions)


def test_kkt_check_rejects_one_ulp_cash_when_the_optimum_needs_more() -> None:
    distribution = _distribution((0.5, 0.5 - 1e-10, 1e-10))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02"),
        top_ns=(1, 1),
        payout_multipliers=(2.05, 2.05),
    )

    solved = solve_joint_kelly(distribution, payouts)
    check_joint_kelly_kkt(distribution, payouts, solved)
    assert 1.0 - fsum(float(fraction) for fraction in solved) > 1e-10

    with pytest.raises(ValueError, match="KKT"):
        check_joint_kelly_kkt(distribution, payouts, [0.5, 0.5 - 2.0**-53])


def test_kkt_check_treats_safe_sub_ulp_cash_as_zero() -> None:
    distribution = _distribution((1 / 3, 1 / 3, 1 / 3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02", "03"),
        top_ns=(1, 1, 1),
        payout_multipliers=(4.0, 4.0, 4.0),
    )
    # The optimum stakes each horse in proportion to its probability and keeps
    # no cash; literal fractions keep the sub-ulp cash independent of solver rounding.
    almost_full = np.array((1 / 3, 1 / 3, 1 / 3))
    almost_full[0] = np.nextafter(almost_full[0], 0.0)

    assert float(np.sum(almost_full)) < 1.0
    check_joint_kelly_kkt(distribution, payouts, almost_full)


def test_kkt_check_allows_rounding_for_positive_cash() -> None:
    distribution = _distribution((0.999999975, 0.0000000125, 0.0000000125))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(1,),
        payout_multipliers=(2.0,),
    )

    fractions = solve_joint_kelly(distribution, payouts, max_iterations=1)
    cash = 1.0 - fsum(float(fraction) for fraction in fractions)

    assert 1e-12 < cash < 1e-7
    check_joint_kelly_kkt(distribution, payouts, fractions)


def test_kkt_check_rejects_fractions_above_rounding_allowance() -> None:
    distribution = _distribution((0.2, 0.5, 0.3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(1,),
        payout_multipliers=(6.0,),
    )

    with pytest.raises(ValueError, match="sum to at most one"):
        check_joint_kelly_kkt(distribution, payouts, [1.0 + 5e-10])


def test_solver_normalises_allowed_distribution_rounding() -> None:
    trifecta = _trifecta((0.2, 0.5, 0.3))
    trifecta[0, 1, 2] += 5e-10
    distribution = RaceOutcomeDistribution(
        horse_numbers=("01", "02", "03"),
        trifecta=trifecta,
        place_top_n=3,
    )
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(1,),
        payout_multipliers=(6.0,),
    )

    fractions = solve_joint_kelly(distribution, payouts, tolerance=1e-12)

    check_joint_kelly_kkt(distribution, payouts, fractions, tolerance=1e-12)


@pytest.mark.parametrize(
    "win_probabilities",
    [
        (0.2, 0.5, 0.3),
        (0.45, 0.25, 0.18, 0.12),
        (0.32, 0.25, 0.18, 0.15, 0.1),
    ],
)
def test_refinement_converges_from_near_optimum_with_a_dominated_copy(
    win_probabilities: tuple[float, ...],
) -> None:
    distribution = _distribution_from_win_probabilities(win_probabilities)
    first_probability = outcome_probability(distribution, "01", top_n=1)
    second_probability = outcome_probability(distribution, "02", top_n=distribution.place_top_n)
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02"),
        top_ns=(1, distribution.place_top_n),
        payout_multipliers=(1.5 / first_probability, 1.2 / second_probability),
    )
    payouts = np.concatenate((payouts, payouts[..., :1] * (1.0 - 2e-4)), axis=-1)

    fractions = solve_joint_kelly(distribution, payouts, max_iterations=500)

    check_joint_kelly_kkt(distribution, payouts, fractions)


def test_refinement_handles_a_fixed_seed_random_regression_set() -> None:
    random = np.random.default_rng(7)

    for _ in range(5):
        horse_count = int(random.integers(5, 17))
        win_probabilities = np.exp(random.normal(0.0, 1.2, horse_count))
        win_probabilities /= float(np.sum(win_probabilities))
        distribution = _distribution_from_win_probabilities(tuple(win_probabilities))
        horse_numbers: list[str] = []
        top_ns: list[int] = []
        payout_multipliers: list[float] = []
        selected_bets: set[tuple[int, int]] = set()
        for _ in range(int(random.integers(1, 19))):
            horse_index = int(random.integers(horse_count))
            top_n = 1 if random.random() < 0.6 else distribution.place_top_n
            if (horse_index, top_n) in selected_bets:
                continue
            horse_number = f"{horse_index + 1:02d}"
            probability = outcome_probability(distribution, horse_number, top_n=top_n)
            horse_numbers.append(horse_number)
            top_ns.append(top_n)
            payout_multipliers.append(max(1.01, probability**-1 * random.uniform(1.1, 1.6)))
            selected_bets.add((horse_index, top_n))
        payouts = outcome_payout_multipliers(
            distribution,
            horse_numbers=tuple(horse_numbers),
            top_ns=tuple(top_ns),
            payout_multipliers=tuple(payout_multipliers),
        )

        for max_iterations in (1, 5, 50):
            fractions = solve_joint_kelly(distribution, payouts, max_iterations=max_iterations)

            check_joint_kelly_kkt(distribution, payouts, fractions)


def test_refinement_reaches_optima_below_the_pruning_threshold() -> None:
    # Win bets cover every horse but one with probability 1e-13 to 1e-10, plus a
    # few place bets. Optimal weights then fall below _MIN_WEIGHT, so refinement
    # must not prune them.
    random = np.random.default_rng(21)

    for race_index in range(24):
        horse_count = int(random.integers(5, 11))
        uncovered_probability = 10.0 ** random.uniform(-13.0, -10.0)
        win_probabilities = np.exp(random.normal(0.0, 0.8, horse_count))
        win_probabilities[-1] = 0.0
        win_probabilities *= (1.0 - uncovered_probability) / float(np.sum(win_probabilities))
        win_probabilities[-1] = uncovered_probability
        distribution = _distribution_from_win_probabilities(tuple(win_probabilities))
        horse_numbers = tuple(f"{index + 1:02d}" for index in range(horse_count - 1))
        top_ns = (1,) * (horse_count - 1)
        payout_multipliers = tuple(
            random.uniform(1.0, 1.4) / win_probabilities[index] for index in range(horse_count - 1)
        )
        if race_index % 2:
            for index in random.choice(horse_count - 1, 2, replace=False):
                horse_number = f"{index + 1:02d}"
                probability = outcome_probability(
                    distribution, horse_number, top_n=distribution.place_top_n
                )
                horse_numbers += (horse_number,)
                top_ns += (distribution.place_top_n,)
                payout_multipliers += (random.uniform(0.95, 1.2) / probability,)
        payouts = outcome_payout_multipliers(
            distribution,
            horse_numbers=horse_numbers,
            top_ns=top_ns,
            payout_multipliers=payout_multipliers,
        )

        fractions = solve_joint_kelly(distribution, payouts, max_iterations=50)

        check_joint_kelly_kkt(distribution, payouts, fractions)


@pytest.mark.parametrize("value", [-1, 1001, True, 1.0])
def test_solver_rejects_invalid_refinement_iteration_limits(value: object) -> None:
    distribution = _distribution((0.2, 0.5, 0.3))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01",),
        top_ns=(1,),
        payout_multipliers=(6.0,),
    )

    with pytest.raises(ValueError, match="max_refinement_iterations"):
        solve_joint_kelly(
            distribution,
            payouts,
            max_refinement_iterations=value,  # type: ignore[arg-type]
        )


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


def _distribution_from_win_probabilities(
    win_probabilities: tuple[float, ...],
) -> RaceOutcomeDistribution:
    horse_numbers = tuple(f"{index + 1:02d}" for index in range(len(win_probabilities)))
    trifecta = np.zeros((len(win_probabilities),) * 3)
    for first, first_probability in enumerate(win_probabilities):
        for second, second_probability in enumerate(win_probabilities):
            if second == first:
                continue
            remaining_after_first = 1.0 - first_probability
            for third, third_probability in enumerate(win_probabilities):
                if third in (first, second):
                    continue
                trifecta[first, second, third] = (
                    first_probability
                    * second_probability
                    / remaining_after_first
                    * third_probability
                    / (remaining_after_first - second_probability)
                )
    return RaceOutcomeDistribution(
        horse_numbers=horse_numbers,
        trifecta=trifecta,
        place_top_n=2,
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


def test_grouped_outcomes_give_the_allocation_of_the_complete_distribution() -> None:
    distribution = _distribution((0.45, 0.35, 0.2))
    payouts = outcome_payout_multipliers(
        distribution,
        horse_numbers=("01", "02", "03"),
        top_ns=(1, 1, 2),
        payout_multipliers=(2.6, 3.1, 1.9),
    )
    complete = solve_joint_kelly(distribution, payouts)
    possible = distribution.trifecta > 0
    rows, group = np.unique(payouts[possible], axis=0, return_inverse=True)
    chances = np.bincount(group.reshape(-1), distribution.trifecta[possible])

    fractions = solve_outcome_kelly(chances, rows)

    np.testing.assert_allclose(fractions, complete, atol=1e-8)
    check_joint_kelly_kkt(distribution, payouts, fractions)


def test_outcome_allocation_handles_dozens_of_overlapping_bets() -> None:
    rng = np.random.default_rng(3)
    chances = rng.dirichlet(np.full(400, 0.3)) + 1e-9
    chances /= chances.sum()
    pays = rng.random((400, 60)) < 0.08
    returns = pays * (1.4 / np.maximum(chances @ pays, 1e-3))

    fractions = solve_outcome_kelly(chances, returns)

    wealth = 1 - fractions.sum() + returns @ fractions
    gradients = (chances / wealth) @ returns
    assert fractions.min() >= 0
    assert 0 < fractions.sum() < 1
    assert (chances / wealth).sum() == pytest.approx(1, abs=1e-8)
    np.testing.assert_allclose(gradients[fractions > 0], 1, atol=2e-9)
    assert gradients[fractions == 0].max(initial=0) <= 1 + 2e-9


@pytest.mark.parametrize(
    ("chances", "returns", "message"),
    [
        ([0.5, 0.5], [[1.0]], "one row per outcome"),
        ([0.5, 0.5], np.zeros((2, 0)), "include a bet"),
        ([1.0, 0.0], [[1.0], [2.0]], "must be positive"),
        ([0.5, 0.4], [[1.0], [2.0]], "sum to one"),
        ([0.5, 0.5], [[1.0], [-2.0]], "non-negative"),
    ],
)
def test_outcome_allocation_rejects_invalid_inputs(
    chances: list[float], returns: list[list[float]], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        solve_outcome_kelly(chances, returns)
