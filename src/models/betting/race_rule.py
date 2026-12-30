"""Decide which tickets of one race to buy and for how much (ADR-061, ADR-063).

Both rules share one procedure: correct the expected value, keep the tickets above a floor,
divide the money by a joint Kelly allocation, round to 100 yen and respect the limits. They
differ in their values only. The yearly fit and check use these functions, and a race day
must use them as well.
numpy only; no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, get_args

import numpy as np

from models.betting.joint_kelly import solve_outcome_kelly
from models.betting.race_tickets import (
    COVER_SIDE,
    MAIN_SIDE,
    RaceTickets,
    paying_outcomes,
)
from models.betting.value_correction import ValueCurve
from models.dataset.combination_arrays import PAID_POOLS, PaidPool
from models.dataset.stage_arrays import MINIMUM_STAGE_RUNNERS, BoolArray, FloatArray, IntArray

type SkipReason = Literal[
    "fewer_than_eight_runners",
    "no_eligible_bet",
    "allocation_not_solved",
    "below_race_floor",
    "rounded_to_zero",
    "budget_exhausted",
]
SKIP_REASONS: Final[tuple[SkipReason, ...]] = get_args(SkipReason.__value__)

# Values fixed by ADR-061 and ADR-063 before any 2026 result; an ADR changes them.
MINIMUM_EXPECTED_VALUE: Final = 1.05
MAXIMUM_CANDIDATES: Final = 60
STAKE_UNIT_YEN: Final = 100
RACE_LIMIT_YEN: Final = 5_000
YEAR_LIMIT_YEN: Final = 100_000
SIDED_MINIMUM_PROBABILITY: Final = 0.01
SIDED_FLOORS: Final = (1.20, 1.30)
UNIFORM_FLOOR: Final = 1.30


@dataclass(frozen=True)
class RuleValues:
    """Hold the values that turn the shared procedure into one rule.

    ``curves[pool]`` holds the main and the cover curve, and ``value_floors`` the lowest
    corrected value of each side. A race whose allocated share of the money is below
    ``strength_floor`` is skipped. ``scale_yen`` is the money that a share of one stands for.
    """

    minimum_probability: float
    value_floors: tuple[float, float]
    curves: Mapping[PaidPool, tuple[ValueCurve, ValueCurve]]
    strength_floor: float
    scale_yen: int

    def __post_init__(self) -> None:
        """Require curves for every pool and usable limits."""
        if set(self.curves) != set(PAID_POOLS):
            raise ValueError("a rule needs curves for every pool")
        if not 0 <= self.minimum_probability < 1 or not self.strength_floor >= 0:
            raise ValueError("a rule needs a probability limit and a non-negative race floor")
        if min(self.value_floors) <= 1:
            raise ValueError("the floors of the corrected value must exceed one")
        if isinstance(self.scale_yen, bool) or self.scale_yen < 1:
            raise ValueError("scale_yen must be a positive integer")


def sided_rule(
    curves: Mapping[PaidPool, tuple[ValueCurve, ValueCurve]], scale_yen: int
) -> RuleValues:
    """Return the rule of ADR-063: a curve and a floor per side, and no race floor."""
    return RuleValues(SIDED_MINIMUM_PROBABILITY, SIDED_FLOORS, curves, 0.0, scale_yen)


def uniform_rule(
    curves: Mapping[PaidPool, ValueCurve], strength_floor: float, scale_yen: int
) -> RuleValues:
    """Return the rule of ADR-061: one curve per pool, one floor, and the strongest races."""
    both = {pool: (curve, curve) for pool, curve in curves.items()}
    return RuleValues(0.0, (UNIFORM_FLOOR, UNIFORM_FLOOR), both, strength_floor, scale_yen)


@dataclass(frozen=True)
class Allocation:
    """Hold the candidates of one race in layout order and their shares of the money."""

    tickets: IntArray
    corrected_values: FloatArray
    fractions: FloatArray

    @property
    def strength(self) -> float:
        """Return the allocated share of the money, ``K`` of ADR-061."""
        return float(self.fractions.sum())


@dataclass(frozen=True)
class RaceDecision:
    """Hold the purchase of one race, the largest stake first, or why nothing is bought.

    ``skip_reason`` is None exactly when ``tickets`` is not empty.
    """

    tickets: IntArray
    corrected_values: FloatArray
    fractions: FloatArray
    stakes_yen: IntArray
    skip_reason: SkipReason | None


def valued_tickets(tickets: RaceTickets) -> BoolArray:
    """Mark the tickets worth a look: ``R`` of 1.05 or more and an expected payout above one.

    The 2026 check judges all of them (ADR-061, decision 3).
    """
    return (tickets.expected_values >= MINIMUM_EXPECTED_VALUE) & (tickets.expected_payouts > 1)


def corrected_values(tickets: RaceTickets, rule: RuleValues) -> FloatArray:
    """Return the corrected expected value of every ticket; NaN where the rule never buys."""
    usable = valued_tickets(tickets) & (tickets.probabilities >= rule.minimum_probability)
    result = np.full(len(usable), np.nan)
    pools, sides, values = tickets.layout.pools, tickets.sides, tickets.expected_values
    for index, pool in enumerate(PAID_POOLS):
        for side in (MAIN_SIDE, COVER_SIDE):
            rows = np.flatnonzero(usable & (pools == index) & (sides == side))
            result[rows] = rule.curves[pool][side].apply(values[rows])
    return result


def allocate_race(tickets: RaceTickets, rule: RuleValues) -> Allocation:
    """Choose the candidates of one race and divide the money between them.

    Raises:
        RuntimeError: If the joint Kelly allocation cannot be solved.
    """
    corrected = corrected_values(tickets, rule)
    floors = np.array(rule.value_floors)[tickets.sides]
    # A NaN compares false, so a ticket without a corrected value never passes.
    chosen = np.flatnonzero(corrected >= floors)
    if len(chosen) > MAXIMUM_CANDIDATES:
        edge = (corrected[chosen] - 1) / (tickets.expected_payouts[chosen] - 1)
        # The stable sort leaves equal edges in layout order.
        chosen = np.sort(chosen[np.argsort(-edge, kind="stable")[:MAXIMUM_CANDIDATES]])
    if not len(chosen):
        return Allocation(chosen, corrected[chosen], np.empty(0))
    probabilities, pays = paying_outcomes(tickets, chosen)
    multipliers = (
        tickets.expected_payouts[chosen] * corrected[chosen] / tickets.expected_values[chosen]
    )
    fractions = solve_outcome_kelly(probabilities / probabilities.sum(), pays * multipliers)
    return Allocation(chosen, corrected[chosen], fractions)


def rounded_units(fractions: FloatArray, scale_yen: int) -> IntArray:
    """Return the stake of each share in units of 100 yen, rounded half up."""
    return np.floor(scale_yen * fractions / STAKE_UNIT_YEN + 0.5).astype(np.int64)


def limited_units(units: IntArray, limit_yen: int) -> IntArray:
    """Shrink the stakes of one race in proportion, rounding down, to fit into the limit."""
    total = int(units.sum())
    if total * STAKE_UNIT_YEN <= limit_yen:
        return units
    # Integers keep the product exact: floor(units * 100 * limit / (total * 100) / 100).
    return units * limit_yen // (total * STAKE_UNIT_YEN)


def decide_race(
    tickets: RaceTickets | None,
    rule: RuleValues,
    *,
    spent_in_race_yen: int = 0,
    spent_in_year_yen: int = 0,
) -> RaceDecision:
    """Apply the whole rule to one race.

    Args:
        tickets: The race's tickets, or None when fewer than eight horses were on sale.
        rule: The values of the rule.
        spent_in_race_yen: What was already bought in this race.
        spent_in_year_yen: What was already bought in this calendar year.
    """
    if min(spent_in_race_yen, spent_in_year_yen) < 0:
        raise ValueError("money already spent must not be negative")
    if tickets is None or len(tickets.horse_numbers) < MINIMUM_STAGE_RUNNERS:
        return _skipped("fewer_than_eight_runners")
    try:
        allocation = allocate_race(tickets, rule)
    except RuntimeError:
        return _skipped("allocation_not_solved")
    return stake_allocation(
        allocation,
        rule,
        spent_in_race_yen=spent_in_race_yen,
        spent_in_year_yen=spent_in_year_yen,
    )


def stake_allocation(
    allocation: Allocation, rule: RuleValues, *, spent_in_race_yen: int, spent_in_year_yen: int
) -> RaceDecision:
    """Turn an allocation into stakes within what is left for the race and the year."""
    if not len(allocation.tickets):
        return _skipped("no_eligible_bet")
    if allocation.strength < rule.strength_floor:
        return _skipped("below_race_floor")
    units = rounded_units(allocation.fractions, rule.scale_yen)
    if not units.any():
        return _skipped("rounded_to_zero")
    units = limited_units(units, max(RACE_LIMIT_YEN - spent_in_race_yen, 0))
    total = int(units.sum()) * STAKE_UNIT_YEN
    if not total or total > max(YEAR_LIMIT_YEN - spent_in_year_yen, 0):
        return _skipped("budget_exhausted")
    # Layout order settles equal stakes and equal shares: pools first, then horse numbers.
    order = np.lexsort((allocation.tickets, -allocation.fractions, -units))
    order = order[units[order] > 0]
    return RaceDecision(
        allocation.tickets[order],
        allocation.corrected_values[order],
        allocation.fractions[order],
        units[order] * STAKE_UNIT_YEN,
        None,
    )


def _skipped(reason: SkipReason) -> RaceDecision:
    nothing = np.empty(0, dtype=np.int64)
    return RaceDecision(nothing, np.empty(0), np.empty(0), nothing, reason)


__all__ = [
    "MAXIMUM_CANDIDATES",
    "MINIMUM_EXPECTED_VALUE",
    "RACE_LIMIT_YEN",
    "SKIP_REASONS",
    "STAKE_UNIT_YEN",
    "YEAR_LIMIT_YEN",
    "Allocation",
    "RaceDecision",
    "RuleValues",
    "SkipReason",
    "allocate_race",
    "corrected_values",
    "decide_race",
    "limited_units",
    "rounded_units",
    "sided_rule",
    "stake_allocation",
    "uniform_rule",
    "valued_tickets",
]
