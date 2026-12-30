"""Build single races with chosen ticket values for the betting rule tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from models.betting.race_tickets import RaceTickets, ticket_layout
from models.betting.value_correction import ValueCurve
from models.dataset.combination_arrays import PAID_POOLS, PaidPool
from models.probability.plackett_luce import top3_order_probabilities

type Ticket = tuple[PaidPool, tuple[int, ...]]
IDENTITY = ValueCurve(0.0, 1.0, 1)


def curve(intercept: float, slope: float) -> ValueCurve:
    """Return a curve; the number of tickets behind it does not matter here."""
    return ValueCurve(intercept, slope, 1)


def race_of(
    win: Sequence[float],
    values: Mapping[Ticket, float],
    *,
    numbers: Sequence[int] | None = None,
    win_odds: Sequence[float] | None = None,
) -> RaceTickets:
    """Return a race whose named tickets have the given expected value ``R``.

    Every other ticket has an expected payout of one, so no rule looks at it.
    """
    shares = np.asarray(win, dtype=np.float64) / np.sum(win)
    runners = len(shares)
    orders = top3_order_probabilities(np.log(shares))
    layout = ticket_layout(runners)
    a, b, c = layout.members.T
    chances = (
        shares[a],
        orders.quinella[a, b],
        orders.wide[a, b],
        orders.trio[a, b, c],
    )
    probabilities = np.choose(layout.pools, chances)
    named = np.arange(1, runners + 1) if numbers is None else np.asarray(numbers)
    race = RaceTickets(
        named.astype(np.int64),
        orders.trifecta,
        np.asarray(1 / shares if win_odds is None else win_odds, dtype=np.float64),
        probabilities,
        np.ones(len(probabilities)),
    )
    payouts = np.ones(len(probabilities))
    for ticket, value in values.items():
        index = index_of(race, ticket)
        payouts[index] = value / probabilities[index]
    return RaceTickets(
        race.horse_numbers, race.trifecta, race.quoted_win_odds, probabilities, payouts
    )


def index_of(race: RaceTickets, ticket: Ticket) -> int:
    """Return the layout position of one ticket."""
    pool, horses = ticket
    for index in np.flatnonzero(race.layout.pools == PAID_POOLS.index(pool)).tolist():
        if race.numbers_of(index) == horses:
            return int(index)
    raise AssertionError(f"no ticket {ticket}")


def names_of(race: RaceTickets, tickets: np.ndarray) -> list[Ticket]:
    """Return the pool and horse numbers of some layout positions."""
    return [(PAID_POOLS[int(race.layout.pools[t])], race.numbers_of(t)) for t in tickets.tolist()]
