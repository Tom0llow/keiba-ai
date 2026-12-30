"""Summarise the purchases of one calendar year with the definitions of ADR-043, decision 7.

``betting_metrics`` serves the operating win and place path; this module takes races with
tickets of any pool and side. No I/O.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from models.betting.race_tickets import SIDES
from models.dataset.combination_arrays import PAID_POOLS
from models.dataset.stage_arrays import BoolArray, IntArray


@dataclass(frozen=True)
class RacePurchase:
    """Hold the settled tickets bought in one race; pools and sides are indexes.

    ``won`` marks the paid tickets. A refund is a receipt but no win.
    """

    pools: IntArray
    sides: IntArray
    stakes_yen: IntArray
    receipts_yen: IntArray
    won: BoolArray


def purchase_metrics(purchases: Sequence[RacePurchase]) -> dict[str, object]:
    """Return the totals of one year's purchases, given in the order they were made.

    A losing streak counts purchased races without a paid ticket, a refunded one included.
    The drawdown starts at zero.
    """
    stakes = np.array([int(race.stakes_yen.sum()) for race in purchases], dtype=np.int64)
    receipts = np.array([int(race.receipts_yen.sum()) for race in purchases], dtype=np.int64)
    hits = np.array([bool(race.won.any()) for race in purchases], dtype=np.bool_)
    balance = np.concatenate(([0], np.cumsum(receipts - stakes)))
    longest = streak = 0
    for hit in hits.tolist():
        streak = 0 if hit else streak + 1
        longest = max(longest, streak)
    return {
        **_totals(int(stakes.sum()), int(receipts.sum())),
        "net_yen": int(receipts.sum() - stakes.sum()),
        "purchased_races": len(purchases),
        "hit_races": int(np.count_nonzero(hits)),
        "hit_rate": float(hits.mean()) if len(hits) else None,
        "maximum_drawdown_yen": int((np.maximum.accumulate(balance) - balance).max()),
        "maximum_consecutive_losses": longest,
        "pools": {
            name: _tickets(purchases, "pools", index) for index, name in enumerate(PAID_POOLS)
        },
        "sides": {name: _tickets(purchases, "sides", index) for index, name in enumerate(SIDES)},
    }


def _tickets(purchases: Sequence[RacePurchase], field: str, index: int) -> dict[str, object]:
    tickets = hits = stake = receipt = 0
    for race in purchases:
        chosen = getattr(race, field) == index
        tickets += int(np.count_nonzero(chosen))
        hits += int(np.count_nonzero(race.won[chosen]))
        stake += int(race.stakes_yen[chosen].sum())
        receipt += int(race.receipts_yen[chosen].sum())
    return {"tickets": tickets, "hits": hits, **_totals(stake, receipt)}


def _totals(stake: int, receipt: int) -> dict[str, object]:
    return {
        "stake_yen": stake,
        "receipt_yen": receipt,
        "recovery_rate": receipt / stake if stake else None,
    }


__all__ = ["RacePurchase", "purchase_metrics"]
