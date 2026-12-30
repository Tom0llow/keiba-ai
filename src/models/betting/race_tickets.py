"""List every ticket of one race with its probability, expected payout and side (ADR-063).

Win, quinella, wide and trio tickets follow one another, each in dictionary order of the
horse numbers. The payout lists of the as-of datamart have the same order, so a ticket and
its payout share one position. numpy only; no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache, cached_property
from typing import Final

import numpy as np

from make_features.asof_history.combinations import runner_pairs, runner_trios
from models.dataset.combination_arrays import PAID_POOLS, combination_count
from models.dataset.stage_arrays import BoolArray, FloatArray, IntArray

MAIN_HORSE, RIVAL_HORSE, OUTSIDER = 0, 1, 2
MAIN_SIDE, COVER_SIDE = 0, 1
SIDES: Final = ("main", "cover")
# Lines of ADR-063, decision 1: the share of the best win probability a horse needs.
MAIN_SHARE: Final = 0.8
RIVAL_SHARE: Final = 0.3
MAXIMUM_MAIN_HORSES: Final = 3


@dataclass(frozen=True)
class TicketLayout:
    """Describe the tickets of a race with a given number of runners.

    ``pools`` indexes ``PAID_POOLS``. ``members`` has one row per ticket with the positions
    of its horses; an unused place holds -1.
    """

    pools: IntArray
    members: IntArray


@cache
def ticket_layout(runners: int) -> TicketLayout:
    """Return the shared, read-only layout of every race with this many runners."""
    singles = (np.arange(runners),)
    groups = (singles, runner_pairs(runners), runner_pairs(runners), runner_trios(runners))
    counts = [combination_count(pool, runners) for pool in PAID_POOLS]
    members = np.full((sum(counts), 3), -1, dtype=np.int64)
    start = 0
    for group, count in zip(groups, counts, strict=True):
        for place, positions in enumerate(group):
            members[start : start + count, place] = positions
        start += count
    pools = np.repeat(np.arange(len(PAID_POOLS)), counts)
    for values in (pools, members):
        values.setflags(write=False)
    return TicketLayout(pools, members)


@dataclass(frozen=True)
class RaceTickets:
    """Hold one race's top-three distribution and all its tickets in layout order.

    ``trifecta[i, j, k]`` is the probability that the runners at these positions finish
    first, second and third. ``quoted_win_odds`` are the freeze-time win odds and only break
    ties between equally likely horses. ``expected_payouts`` is what a ticket is expected to
    return per yen when it wins.
    """

    horse_numbers: IntArray
    trifecta: FloatArray
    quoted_win_odds: FloatArray
    probabilities: FloatArray
    expected_payouts: FloatArray

    def __post_init__(self) -> None:
        """Require one value per runner or ticket and usable numbers."""
        runners = len(self.horse_numbers)
        tickets = len(ticket_layout(runners).pools)
        if self.trifecta.shape != (runners,) * 3 or self.quoted_win_odds.shape != (runners,):
            raise ValueError("race tickets need one value per runner")
        if self.probabilities.shape != (tickets,) or self.expected_payouts.shape != (tickets,):
            raise ValueError("race tickets need one value per ticket of the layout")
        if not np.all(np.isfinite(self.probabilities) & np.isfinite(self.expected_payouts)):
            raise ValueError("ticket probabilities and expected payouts must be finite")

    @property
    def layout(self) -> TicketLayout:
        """Return the pools and horses of the tickets."""
        return ticket_layout(len(self.horse_numbers))

    @property
    def win_probabilities(self) -> FloatArray:
        """Return the win probability of each runner."""
        return self.probabilities[: len(self.horse_numbers)]

    @cached_property
    def expected_values(self) -> FloatArray:
        """Return the uncorrected expected return per yen, ``R`` of ADR-061."""
        return self.probabilities * self.expected_payouts

    @cached_property
    def sides(self) -> IntArray:
        """Return the side of each ticket: main with a main horse and without an outsider."""
        roles = horse_roles(self.win_probabilities, self.quoted_win_odds, self.horse_numbers)
        # Position -1 reads the appended rival, which decides nothing.
        of_member = np.append(roles, RIVAL_HORSE)[self.layout.members]
        main = np.any(of_member == MAIN_HORSE, axis=1) & ~np.any(of_member == OUTSIDER, axis=1)
        return np.where(main, MAIN_SIDE, COVER_SIDE)

    def numbers_of(self, ticket: int) -> tuple[int, ...]:
        """Return the horse numbers of one ticket in rising order."""
        members = self.layout.members[ticket]
        return tuple(self.horse_numbers[members[members >= 0]].tolist())


def horse_roles(win: FloatArray, win_odds: FloatArray, horse_numbers: IntArray) -> IntArray:
    """Return the role of each runner: main horse, rival or outsider.

    At most three horses are main ones, the most likely first; equal probabilities go to the
    lower win odds and then to the lower horse number.
    """
    best = win.max()
    order = np.lexsort((horse_numbers, win_odds, -win))
    rank = np.empty(len(win), dtype=np.int64)
    rank[order] = np.arange(len(win))
    main = (win >= MAIN_SHARE * best) & (rank < MAXIMUM_MAIN_HORSES)
    return np.where(main, MAIN_HORSE, np.where(win >= RIVAL_SHARE * best, RIVAL_HORSE, OUTSIDER))


def paying_outcomes(tickets: RaceTickets, chosen: IntArray) -> tuple[FloatArray, BoolArray]:
    """Group the finishing orders of a race by which of the chosen tickets they pay.

    Orders that pay the same tickets are one outcome for a bettor, so a portfolio over
    thousands of orders needs only a few rows.

    Returns:
        The probability of each outcome that can happen, and one row per outcome with one
        mark per chosen ticket.
    """
    first, second, third = np.nonzero(tickets.trifecta > 0)
    runners = len(tickets.horse_numbers)
    orders = np.arange(len(first))
    winner = np.zeros((len(first), runners + 1), dtype=np.bool_)
    # The extra last column stands for an unused place of a ticket and is always true.
    winner[:, runners] = True
    winner[orders, first] = True
    top_two = winner.copy()
    top_two[orders, second] = True
    top_three = top_two.copy()
    top_three[orders, third] = True
    placed = (winner, top_two, top_three, top_three)
    layout = tickets.layout
    pays = np.empty((len(first), len(chosen)), dtype=np.bool_)
    for column, ticket in enumerate(chosen.tolist()):
        table = placed[int(layout.pools[ticket])]
        a, b, c = layout.members[ticket].tolist()
        pays[:, column] = table[:, a] & table[:, b] & table[:, c]
    packed = np.ascontiguousarray(np.packbits(pays, axis=1))
    rows = packed.view(np.dtype((np.void, packed.shape[1]))).reshape(-1)
    _, representative, outcome = np.unique(rows, return_index=True, return_inverse=True)
    probabilities = np.bincount(outcome, tickets.trifecta[first, second, third])
    return probabilities, pays[representative]


__all__ = [
    "COVER_SIDE",
    "MAIN_HORSE",
    "MAIN_SHARE",
    "MAIN_SIDE",
    "MAXIMUM_MAIN_HORSES",
    "OUTSIDER",
    "RIVAL_HORSE",
    "RIVAL_SHARE",
    "SIDES",
    "RaceTickets",
    "TicketLayout",
    "horse_roles",
    "paying_outcomes",
    "ticket_layout",
]
