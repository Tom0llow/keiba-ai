"""Tests for the buying rules of ADR-061 and ADR-063 against hand calculations."""

from collections.abc import Mapping

import numpy as np
import pytest

from models.betting import race_rule
from models.betting.race_rule import (
    Allocation,
    RuleValues,
    allocate_race,
    corrected_values,
    decide_race,
    limited_units,
    rounded_units,
    sided_rule,
    stake_allocation,
    uniform_rule,
    valued_tickets,
)
from models.betting.race_tickets import RaceTickets
from models.betting.value_correction import ValueCurve
from models.dataset.combination_arrays import PAID_POOLS, PaidPool
from tests.rule_fixtures import IDENTITY, Ticket, curve, index_of, names_of, race_of

# Horses 1 and 2 are main, 3 and 4 rivals, the rest outsiders.
WIN = [0.3, 0.25, 0.15, 0.1, 0.08, 0.06, 0.04, 0.02]


def _sided(
    curves: Mapping[PaidPool, tuple[ValueCurve, ValueCurve]] | None = None, scale: int = 10_000
) -> RuleValues:
    both = {pool: (IDENTITY, IDENTITY) for pool in PAID_POOLS}
    return sided_rule({**both, **(curves or {})}, scale)


def _uniform(floor: float = 0.0, scale: int = 10_000) -> RuleValues:
    return uniform_rule({pool: IDENTITY for pool in PAID_POOLS}, floor, scale)


def _candidates(race: RaceTickets, rule: RuleValues) -> list[Ticket]:
    return names_of(race, allocate_race(race, rule).tickets)


def test_the_fixed_values_are_those_of_the_decisions() -> None:
    assert (race_rule.MINIMUM_EXPECTED_VALUE, race_rule.MAXIMUM_CANDIDATES) == (1.05, 60)
    assert (race_rule.STAKE_UNIT_YEN, race_rule.RACE_LIMIT_YEN) == (100, 5_000)
    assert race_rule.YEAR_LIMIT_YEN == 100_000
    sided, uniform = _sided(), _uniform(0.05)
    assert (sided.minimum_probability, sided.value_floors) == (0.01, (1.20, 1.30))
    assert sided.strength_floor == 0
    assert (uniform.minimum_probability, uniform.value_floors) == (0.0, (1.30, 1.30))
    assert uniform.strength_floor == 0.05


def test_the_main_side_needs_less_than_the_cover_side() -> None:
    race = race_of(
        WIN,
        {
            ("win", (1,)): 1.21,
            ("win", (2,)): 1.19,
            ("win", (3,)): 1.29,
            ("win", (4,)): 1.31,
            ("quinella", (1, 3)): 1.21,
            ("quinella", (1, 5)): 1.29,
            ("wide", (2, 6)): 1.31,
        },
    )
    assert _candidates(race, _sided()) == [
        ("win", (1,)),
        ("win", (4,)),
        ("quinella", (1, 3)),
        ("wide", (2, 6)),
    ]
    # ADR-061 uses one floor for both sides.
    assert _candidates(race, _uniform()) == [("win", (4,)), ("wide", (2, 6))]


def test_a_floor_is_inside_and_each_pool_and_side_has_its_own_curve() -> None:
    race = race_of(WIN, {("win", (1,)): 2.0, ("win", (3,)): 2.0, ("quinella", (1, 2)): 2.0})
    curves: dict[PaidPool, tuple[ValueCurve, ValueCurve]] = {
        "win": (curve(np.log(1.2), 0.0), curve(np.log(1.29999), 0.0)),
        "quinella": (curve(np.log(0.6), 1.0), IDENTITY),
    }
    rule = _sided(curves)
    values = corrected_values(race, rule)
    assert values[index_of(race, ("win", (1,)))] == pytest.approx(1.2)
    assert values[index_of(race, ("win", (3,)))] == pytest.approx(1.29999)
    assert values[index_of(race, ("quinella", (1, 2)))] == pytest.approx(1.2)
    exact = rule.value_floors[0]
    # exp(log 1.2) may round to either side of 1.2; the comparison itself keeps an equal value.
    assert (exact in _allocated_values(race, rule)) == bool(np.any(values == exact))


def _allocated_values(race: RaceTickets, rule: RuleValues) -> list[float]:
    return [float(value) for value in allocate_race(race, rule).corrected_values]


def test_unlikely_or_poor_tickets_never_become_candidates() -> None:
    race = race_of(
        [0.4, 0.3, 0.2, 0.05, 0.03, 0.012, 0.005, 0.003],
        {("win", (6,)): 3.0, ("win", (7,)): 3.0, ("win", (1,)): 1.049, ("win", (2,)): 1.05},
    )
    # A curve that lifts everything shows that the limits look at the uncorrected values.
    high = curve(1.0, 0.0)
    rule = _sided({"win": (high, high)})
    assert _candidates(race, rule) == [("win", (2,)), ("win", (6,))]
    assert not np.isfinite(corrected_values(race, rule)[index_of(race, ("win", (7,)))])
    # ADR-061 has no limit on the probability, and neither has the criterion for 2026.
    assert ("win", (7,)) in _candidates(race, _uniform())
    assert names_of(race, np.flatnonzero(valued_tickets(race))) == [
        ("win", (2,)),
        ("win", (6,)),
        ("win", (7,)),
    ]


def test_one_ticket_takes_the_kelly_share_at_the_corrected_odds() -> None:
    race = race_of(WIN, {("quinella", (1, 2)): 2.0})
    rule = _sided({"quinella": (curve(np.log(0.7), 1.0), IDENTITY)})
    allocation = allocate_race(race, rule)
    probability = race.probabilities[index_of(race, ("quinella", (1, 2)))]
    # S = 0.7 * 2.0 = 1.4, and the corrected odds are S / P.
    odds = 1.4 / probability
    assert allocation.corrected_values.tolist() == pytest.approx([1.4])
    assert allocation.fractions.tolist() == pytest.approx([(1.4 - 1) / (odds - 1)], abs=1e-9)
    assert allocation.strength == pytest.approx((1.4 - 1) / (odds - 1), abs=1e-9)


def test_at_most_sixty_candidates_by_edge_and_then_by_layout_order() -> None:
    win = [1.0] * 12
    pairs = [(i, j) for i in range(1, 13) for j in range(i + 1, 13)]
    values: dict[Ticket, float] = {("quinella", pair): 1.5 for pair in pairs}
    # Equal horses give equal probabilities, so only the changed tickets differ in edge.
    values["quinella", (11, 12)] = 2.5
    values["win", (12,)] = 1.31
    race = race_of(win, values)
    chosen = _candidates(race, _uniform())
    assert len(chosen) == 60
    edge = {
        ticket: (value - 1) / (value / race.probabilities[index_of(race, ticket)] - 1)
        for ticket, value in values.items()
    }
    ranked = sorted(values, key=lambda t: (-round(edge[t], 12), index_of(race, t)))
    assert chosen == sorted(ranked[:60], key=lambda t: index_of(race, t))
    assert ("quinella", (11, 12)) in chosen
    assert ("quinella", (10, 12)) not in chosen


def test_stakes_round_half_up_to_a_hundred_yen() -> None:
    shares = np.array([0.0049, 0.005, 0.0149, 0.015, 0.0])
    assert rounded_units(shares, 10_000).tolist() == [0, 1, 1, 2, 0]


def test_a_race_above_its_limit_shrinks_in_proportion_and_rounds_down() -> None:
    # 80 units are 8,000 yen; 5,000 of them leave 0.625 of each stake.
    assert limited_units(np.array([60, 19, 1]), 5_000).tolist() == [37, 11, 0]
    assert limited_units(np.array([30, 20]), 5_000).tolist() == [30, 20]
    # 3 / 7 of seven units is exactly three, which a product of floats could miss.
    assert limited_units(np.array([7, 7, 7]), 900).tolist() == [3, 3, 3]


def _allocation(fractions: list[float]) -> Allocation:
    count = len(fractions)
    return Allocation(np.arange(count) + 10, np.full(count, 1.5), np.array(fractions))


def _stakes(fractions: list[float], **spent: int) -> tuple[list[int], list[int], str | None]:
    money = {"spent_in_race_yen": 0, "spent_in_year_yen": 0, **spent}
    decision = stake_allocation(
        _allocation(fractions),
        _sided(),
        spent_in_race_yen=money["spent_in_race_yen"],
        spent_in_year_yen=money["spent_in_year_yen"],
    )
    return decision.tickets.tolist(), decision.stakes_yen.tolist(), decision.skip_reason


def test_money_already_spent_leaves_less_for_the_race_and_the_year() -> None:
    assert _stakes([0.2, 0.1]) == ([10, 11], [2000, 1000], None)
    # 1,500 yen are left for 3,000: half of each stake.
    assert _stakes([0.2, 0.1], spent_in_race_yen=3_500) == ([10, 11], [1000, 500], None)
    assert _stakes([0.2, 0.1], spent_in_race_yen=4_950)[2] == "budget_exhausted"
    assert _stakes([0.2, 0.1], spent_in_race_yen=6_000)[2] == "budget_exhausted"
    # The year never shrinks a race: it fits completely or is not bought.
    assert _stakes([0.2, 0.1], spent_in_year_yen=97_000) == ([10, 11], [2000, 1000], None)
    assert _stakes([0.2, 0.1], spent_in_year_yen=97_100)[2] == "budget_exhausted"
    assert _stakes([0.2, 0.1], spent_in_year_yen=150_000)[2] == "budget_exhausted"
    # Shrinking for the race comes first, so its result is what the year must hold.
    assert _stakes([0.6, 0.4], spent_in_year_yen=95_000) == ([10, 11], [3000, 2000], None)


def test_tickets_are_listed_by_stake_then_share_then_layout() -> None:
    tickets, stakes, _ = _stakes([0.012, 0.03, 0.013, 0.012, 0.001])
    assert tickets == [11, 12, 10, 13]
    assert stakes == [300, 100, 100, 100]


def test_every_reason_to_skip_a_race() -> None:
    good: dict[Ticket, float] = {("win", (1,)): 1.5}
    race = race_of(WIN, good)
    assert decide_race(None, _sided()).skip_reason == "fewer_than_eight_runners"
    small = race_of(WIN[:7], good)
    assert decide_race(small, _sided()).skip_reason == "fewer_than_eight_runners"
    assert decide_race(race_of(WIN, {}), _sided()).skip_reason == "no_eligible_bet"
    share = allocate_race(race, _uniform()).strength
    assert decide_race(race, _uniform(share * 1.001)).skip_reason == "below_race_floor"
    assert decide_race(race, _uniform(share)).skip_reason is None
    assert decide_race(race, _sided(scale=100)).skip_reason == "rounded_to_zero"
    assert decide_race(race, _sided(), spent_in_race_yen=5_000).skip_reason == "budget_exhausted"
    assert set(race_rule.SKIP_REASONS) == {
        "fewer_than_eight_runners",
        "no_eligible_bet",
        "allocation_not_solved",
        "below_race_floor",
        "rounded_to_zero",
        "budget_exhausted",
    }
    skipped = decide_race(race, _sided(scale=100))
    assert skipped.tickets.shape == skipped.stakes_yen.shape == (0,)


def test_a_race_that_cannot_be_solved_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> None:
        raise RuntimeError("no convergence")

    monkeypatch.setattr(race_rule, "solve_outcome_kelly", fail)
    decision = decide_race(race_of(WIN, {("win", (1,)): 1.5}), _sided())
    assert decision.skip_reason == "allocation_not_solved"


def test_a_decision_holds_the_values_of_its_tickets() -> None:
    race = race_of(WIN, {("win", (1,)): 1.5, ("quinella", (2, 3)): 1.8})
    decision = decide_race(race, _sided())
    allocation = allocate_race(race, _sided())
    for row, ticket in enumerate(decision.tickets.tolist()):
        place = allocation.tickets.tolist().index(ticket)
        assert decision.corrected_values[row] == allocation.corrected_values[place]
        assert decision.fractions[row] == allocation.fractions[place]
        assert decision.stakes_yen[row] == int(decision.fractions[row] * 100 + 0.5) * 100


def test_invalid_rules_and_spending_are_rejected() -> None:
    curves = {pool: (IDENTITY, IDENTITY) for pool in PAID_POOLS}
    with pytest.raises(ValueError, match="every pool"):
        sided_rule({"win": (IDENTITY, IDENTITY)}, 100)
    with pytest.raises(ValueError, match="scale_yen"):
        sided_rule(curves, 0)
    with pytest.raises(ValueError, match="race floor"):
        RuleValues(0.0, (1.3, 1.3), curves, -0.1, 100)
    with pytest.raises(ValueError, match="exceed one"):
        RuleValues(0.0, (1.0, 1.3), curves, 0.0, 100)
    with pytest.raises(ValueError, match="must not be negative"):
        decide_race(None, _sided(), spent_in_year_yen=-1)
