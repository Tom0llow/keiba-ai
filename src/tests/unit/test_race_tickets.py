"""Tests for listing, siding and settling every ticket of a race."""

from itertools import combinations, permutations

import numpy as np
import pytest

from models.betting.race_tickets import (
    COVER_SIDE,
    MAIN_HORSE,
    MAIN_SIDE,
    OUTSIDER,
    RIVAL_HORSE,
    RaceTickets,
    horse_roles,
    paying_outcomes,
    ticket_layout,
)
from models.betting.ticket_returns import settle_race
from models.dataset.combination_arrays import PAID_POOLS, PaidPool
from tests.rule_fixtures import index_of, race_of

WIN = [0.3, 0.25, 0.15, 0.1, 0.08, 0.06, 0.04, 0.02]


def test_the_layout_lists_pools_and_horses_in_the_order_of_the_payout_lists() -> None:
    race = race_of(WIN, {}, numbers=[1, 3, 4, 6, 7, 9, 12, 15])
    expected = [
        (pool, horses)
        for pool, size in zip(PAID_POOLS, (1, 2, 2, 3), strict=True)
        for horses in combinations([1, 3, 4, 6, 7, 9, 12, 15], size)
    ]
    layout = ticket_layout(8)
    assert [
        (PAID_POOLS[int(pool)], race.numbers_of(index))
        for index, pool in enumerate(layout.pools.tolist())
    ] == expected
    with pytest.raises(ValueError, match="read-only"):
        layout.pools[0] = 1


def test_roles_follow_the_share_of_the_best_win_probability() -> None:
    # 0.8 and 0.3 of the best are inside; anything below is not.
    win = np.array([0.5, 0.4, 0.399, 0.15, 0.149])
    roles = horse_roles(win, np.ones(5), np.arange(1, 6))
    assert roles.tolist() == [MAIN_HORSE, MAIN_HORSE, RIVAL_HORSE, RIVAL_HORSE, OUTSIDER]


def test_at_most_three_main_horses_and_ties_go_to_lower_odds_then_numbers() -> None:
    win = np.array([0.18, 0.2, 0.18, 0.18, 0.18, 0.08])
    odds = np.array([5.0, 4.0, 6.0, 5.0, 4.5, 9.0])
    roles = horse_roles(win, odds, np.array([1, 2, 3, 4, 5, 6]))
    # Horse 2 is best; of the four equal ones 5 has the lowest odds, then 1 comes before 4.
    assert np.flatnonzero(roles == MAIN_HORSE).tolist() == [0, 1, 4]
    assert np.flatnonzero(roles == RIVAL_HORSE).tolist() == [2, 3, 5]


def test_a_main_side_ticket_has_a_main_horse_and_no_outsider() -> None:
    # Horses 1 and 2 are main, 3 and 4 rivals, the rest outsiders.
    race = race_of(WIN, {})
    sides = {
        ("win", (1,)): MAIN_SIDE,
        ("win", (3,)): COVER_SIDE,
        ("win", (6,)): COVER_SIDE,
        ("quinella", (1, 2)): MAIN_SIDE,
        ("quinella", (2, 4)): MAIN_SIDE,
        ("quinella", (3, 4)): COVER_SIDE,
        ("wide", (1, 6)): COVER_SIDE,
        ("trio", (1, 3, 4)): MAIN_SIDE,
        ("trio", (1, 2, 8)): COVER_SIDE,
    }
    pools: dict[str, PaidPool] = {pool: pool for pool in PAID_POOLS}
    for (pool, horses), side in sides.items():
        assert race.sides[index_of(race, (pools[pool], horses))] == side, (pool, horses)


def test_outcomes_group_the_orders_that_pay_the_same_tickets() -> None:
    race = race_of(WIN, {})
    tickets: list[tuple[PaidPool, tuple[int, ...]]] = [
        ("win", (2,)),
        ("quinella", (1, 2)),
        ("wide", (2, 5)),
        ("trio", (1, 2, 5)),
    ]
    chosen = np.array([index_of(race, ticket) for ticket in tickets])
    probabilities, pays = paying_outcomes(race, chosen)

    def paid(order: tuple[int, ...]) -> tuple[bool, ...]:
        first, second, _ = order
        placed = set(order)
        return (
            first == 2,
            {first, second} == {1, 2},
            {2, 5} <= placed,
            placed == {1, 2, 5},
        )

    expected: dict[tuple[bool, ...], float] = {}
    for order in permutations(range(1, 9), 3):
        i, j, k = (horse - 1 for horse in order)
        expected[paid(order)] = expected.get(paid(order), 0.0) + float(race.trifecta[i, j, k])
    found = {
        tuple(row): chance
        for row, chance in zip(pays.tolist(), probabilities.tolist(), strict=True)
    }
    assert found == pytest.approx(expected)
    np.testing.assert_allclose(probabilities @ pays, race.probabilities[chosen])


def test_race_tickets_reject_values_that_do_not_fit() -> None:
    race = race_of(WIN, {})
    values = race.probabilities
    parts = (race.horse_numbers, race.trifecta, race.quoted_win_odds)
    with pytest.raises(ValueError, match="one value per ticket"):
        RaceTickets(*parts, values[:-1], race.expected_payouts)
    with pytest.raises(ValueError, match="one value per runner"):
        RaceTickets(race.horse_numbers[:-1], *parts[1:], values, race.expected_payouts)
    with pytest.raises(ValueError, match="finite"):
        RaceTickets(*parts, values, np.full(len(values), np.nan))


def _payouts(runners: int, paid: dict[tuple[PaidPool, int], float]) -> dict[PaidPool, np.ndarray]:
    layout = ticket_layout(runners)
    lists: dict[PaidPool, np.ndarray] = {
        pool: np.zeros(int(np.count_nonzero(layout.pools == index)))
        for index, pool in enumerate(PAID_POOLS)
    }
    for (pool, position), value in paid.items():
        lists[pool][position] = value
    return lists


def test_a_ticket_on_a_horse_that_did_not_start_returns_the_stake() -> None:
    started = np.array([True, True, False, True])
    # Horse 1 wins, and 1-2 is the first pair of the quinella and of the wide list.
    settled = settle_race(
        _payouts(4, {("win", 0): 2.4, ("quinella", 0): 7.0, ("wide", 0): 1.8, ("trio", 1): 9.0}),
        started,
    )
    layout = ticket_layout(4)
    with_third = (layout.members == 2).any(axis=1)
    np.testing.assert_array_equal(settled.refunded, with_third)
    np.testing.assert_array_equal(settled.returns[with_third], 1.0)
    assert not settled.won[with_third].any()
    assert settled.returns[~with_third].sum() == pytest.approx(2.4 + 7.0 + 1.8 + 9.0)
    assert int(settled.won.sum()) == 4


def test_settlement_rejects_impossible_payouts() -> None:
    with pytest.raises(ValueError, match="did not start was paid"):
        settle_race(_payouts(4, {("win", 2): 3.0}), np.array([True, True, False, True]))
    lists = _payouts(4, {})
    lists["trio"] = lists["trio"][:-1]
    with pytest.raises(ValueError, match="one value per ticket"):
        settle_race(lists, np.ones(4, dtype=np.bool_))
