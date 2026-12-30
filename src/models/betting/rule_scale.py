"""Choose the money scale and the race floor of a rule from past allocations (ADR-061, ADR-063).

Only allocated shares enter, never a payout: the two values fix how much would have been
spent. numpy only; no I/O.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Final

import numpy as np

from models.betting.race_rule import (
    RACE_LIMIT_YEN,
    STAKE_UNIT_YEN,
    YEAR_LIMIT_YEN,
    limited_units,
    rounded_units,
)
from models.dataset.stage_arrays import FloatArray, IntArray

UNIFORM_RACES_PER_YEAR: Final = 300
UNIFORM_YEARLY_SPENDING_YEN: Final = 90_000

type YearlyShares = Mapping[int, Sequence[FloatArray]]


def yearly_spending(shares: YearlyShares, scale_yen: int) -> dict[int, int]:
    """Return what a scale spends in each year under the race limit, without the year limit.

    ``shares`` holds the allocated shares of every race with a candidate, by year.
    """
    return {
        year: sum(
            int(limited_units(rounded_units(race, scale_yen), RACE_LIMIT_YEN).sum())
            for race in races
        )
        * STAKE_UNIT_YEN
        for year, races in shares.items()
    }


def sided_scale(shares: YearlyShares) -> int:
    """Return the largest scale that keeps every year within the calendar-year limit."""
    return _largest_scale(shares, lambda years: years.max(axis=0) <= YEAR_LIMIT_YEN)


def uniform_scale(shares: YearlyShares) -> int:
    """Return the largest scale whose mean yearly spending stays within 90,000 yen."""
    limit = UNIFORM_YEARLY_SPENDING_YEN * len(shares)
    return _largest_scale(shares, lambda years: years.sum(axis=0) <= limit)


def uniform_strength_floor(shares: YearlyShares) -> float:
    """Return the share of the money that the 300 strongest races a year reach.

    Zero when fewer races than that have a candidate.
    """
    strengths = np.sort([float(race.sum()) for races in shares.values() for race in races])[::-1]
    wanted = UNIFORM_RACES_PER_YEAR * len(shares)
    return float(strengths[wanted - 1]) if len(strengths) >= wanted else 0.0


def _largest_scale(shares: YearlyShares, fits: Callable[[IntArray], np.ndarray]) -> int:
    """Search every integer from a safe upper end downwards.

    Rounding down under the race limit can make a larger scale spend less, so the spending
    does not simply rise with the scale and a bisection could stop early. A lower bound
    that does rise gives the upper end: beyond it no scale can fit.
    """
    if not shares:
        raise ValueError("a money scale needs at least one year")
    flat = {year: _Flat(races) for year, races in shares.items()}
    high = 1
    while bool(
        fits(np.array([[year.least_units(high)] for year in flat.values()]) * STAKE_UNIT_YEN)[0]
    ):
        high *= 2
        if high > _LARGEST_SCALE:
            raise ValueError("no money scale reaches the spending limit")
    for stop in range(high, 0, -_CHUNK):
        scales = np.arange(max(stop - _CHUNK, 0) + 1, stop + 1)
        fitting = np.flatnonzero(
            fits(np.stack([year.units(scales) for year in flat.values()]) * STAKE_UNIT_YEN)
        )
        if len(fitting):
            return int(scales[fitting[-1]])
    raise ValueError("even a scale of one yen exceeds the spending limit")


_CHUNK = 256
_LARGEST_SCALE = 1 << 40


class _Flat:
    """Hold one year's shares in one array, to evaluate many scales at once."""

    def __init__(self, races: Sequence[FloatArray]) -> None:
        # A share of zero never costs anything, at any scale.
        used = [race[race > 0] for race in races if np.any(race > 0)]
        self._shares = np.concatenate(used) if used else np.empty(0)
        self._sizes = np.array([len(race) for race in used], dtype=np.int64)
        self._starts = np.concatenate(([0], np.cumsum(self._sizes)[:-1])).astype(np.int64)

    def units(self, scales: IntArray) -> IntArray:
        """Return the units each scale spends under the race limit."""
        if not len(self._sizes):
            return np.zeros(len(scales), dtype=np.int64)
        units = np.floor(scales[:, None] * self._shares / STAKE_UNIT_YEN + 0.5).astype(np.int64)
        totals = np.add.reduceat(units, self._starts, axis=1)
        above = totals * STAKE_UNIT_YEN > RACE_LIMIT_YEN
        shrunk = (
            units
            * RACE_LIMIT_YEN
            // np.maximum(np.repeat(totals, self._sizes, axis=1) * STAKE_UNIT_YEN, 1)
        )
        kept = np.where(np.repeat(above, self._sizes, axis=1), shrunk, units)
        return np.asarray(kept.sum(axis=1))

    def least_units(self, scale: int) -> int:
        """Return a number of units that this scale and every larger one spend at least."""
        if not len(self._sizes):
            return 0
        # Rounding takes at most half a unit from a ticket. Shrinking to the limit leaves a
        # whole number of units missing, fewer than there are tickets.
        rounded = scale * np.add.reduceat(self._shares, self._starts) / STAKE_UNIT_YEN
        full = RACE_LIMIT_YEN / STAKE_UNIT_YEN - (self._sizes - 1)
        least = np.minimum(rounded - self._sizes / 2, full)
        return int(np.floor(np.maximum(least, 0).sum()))


__all__ = [
    "UNIFORM_RACES_PER_YEAR",
    "UNIFORM_YEARLY_SPENDING_YEN",
    "YearlyShares",
    "sided_scale",
    "uniform_scale",
    "uniform_strength_floor",
    "yearly_spending",
]
