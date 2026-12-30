"""Settle every ticket of one finished race (ADR-043, decision 6). numpy only; no I/O."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from models.betting.race_tickets import ticket_layout
from models.dataset.combination_arrays import PAID_POOLS, PaidPool
from models.dataset.stage_arrays import BoolArray, FloatArray


@dataclass(frozen=True)
class TicketReturns:
    """Hold what each ticket of a race returned per yen, in layout order.

    A refunded ticket returns exactly the stake and is neither won nor lost.
    """

    returns: FloatArray
    refunded: BoolArray

    @property
    def won(self) -> BoolArray:
        """Mark the tickets that were paid."""
        return (self.returns > 0) & ~self.refunded


def settle_race(payouts: Mapping[PaidPool, FloatArray], started: BoolArray) -> TicketReturns:
    """Return the settlement of a race whose payouts are final.

    Args:
        payouts: The payout per yen of every ticket of each pool, zero without one.
        started: One mark per runner; a ticket on a horse that did not start is refunded.

    Raises:
        ValueError: If a list does not fit the runners, or a refunded ticket was paid.
    """
    layout = ticket_layout(len(started))
    returns = np.concatenate([payouts[pool] for pool in PAID_POOLS])
    if returns.shape != layout.pools.shape:
        raise ValueError("payouts must hold one value per ticket of the runners")
    # Position -1 reads the appended mark, so an unused place never causes a refund.
    refunded = ~np.append(started, True)[layout.members].all(axis=1)
    if np.any(returns[refunded] > 0):
        raise ValueError("a ticket on a horse that did not start was paid")
    return TicketReturns(np.where(refunded, 1.0, returns), refunded)


__all__ = ["TicketReturns", "settle_race"]
