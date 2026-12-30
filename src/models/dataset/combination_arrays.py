"""Hold the freeze-time odds and the results of every pair and trio of a race (ADR-064).

Inputs and results are separate types, as for the stage models. Every list follows the
runners in horse-number order: ``runner_pairs`` for quinella and wide, ``runner_trios``
for trio, and one value per runner for win.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from math import comb
from typing import Final, Literal, get_args

import numpy as np

from models.dataset.stage_arrays import FloatArray, IntArray

type Pool = Literal["quinella", "wide", "trio"]
POOLS: Final[tuple[Pool, ...]] = get_args(Pool.__value__)
type PaidPool = Literal["win", "quinella", "wide", "trio"]
PAID_POOLS: Final[tuple[PaidPool, ...]] = get_args(PaidPool.__value__)
_HORSES: Final[Mapping[PaidPool, int]] = {"win": 1, "quinella": 2, "wide": 2, "trio": 3}


def combination_count(pool: PaidPool, runners: int) -> int:
    """Return the number of combinations of a pool in a race."""
    return comb(runners, _HORSES[pool])


@dataclass(frozen=True)
class QuinellaQuotes:
    """Hold the freeze-time quinella odds of each race; NaN is a pair without a price."""

    race_ids: tuple[str, ...]
    odds: tuple[FloatArray, ...]

    def __post_init__(self) -> None:
        """Require one list per race."""
        if len(self.odds) != len(self.race_ids):
            raise ValueError("quinella quotes need one list per race")


@dataclass(frozen=True)
class CombinationOutcomes:
    """Hold the final odds and payouts of each race.

    ``final_odds`` is NaN without a final price; the wide value is the geometric mean of its
    two bounds. A payout is the return on a stake of one, zero for a combination that was
    not paid, and the whole list is None in a race that cannot be settled
    (``payout_status``).
    """

    race_ids: tuple[str, ...]
    payout_status: tuple[str, ...]
    final_odds: Mapping[Pool, tuple[FloatArray, ...]]
    payouts: Mapping[PaidPool, tuple[FloatArray | None, ...]]

    def __post_init__(self) -> None:
        """Require one list per race in every pool."""
        lists = (*self.final_odds.values(), *self.payouts.values(), self.payout_status)
        if set(self.final_odds) != set(POOLS) or set(self.payouts) != set(PAID_POOLS):
            raise ValueError("combination outcomes must cover every pool")
        if any(len(values) != len(self.race_ids) for values in lists):
            raise ValueError("combination outcomes need one list per race")


def require_lengths(pool: PaidPool, lists: tuple[FloatArray | None, ...], sizes: IntArray) -> None:
    """Reject a list whose length is not the number of combinations of its race."""
    lengths = np.array([-1 if values is None else len(values) for values in lists])
    expected = np.array([combination_count(pool, size) for size in sizes.tolist()])
    if len(lengths) != len(expected) or np.any((lengths >= 0) & (lengths != expected)):
        raise ValueError(f"{pool} lists must hold one value per combination of the runners")


__all__ = [
    "PAID_POOLS",
    "POOLS",
    "CombinationOutcomes",
    "PaidPool",
    "Pool",
    "QuinellaQuotes",
    "combination_count",
    "require_lengths",
]
