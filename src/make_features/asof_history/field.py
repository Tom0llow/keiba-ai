"""Calculate one race at freeze: its market and its runners against each other.

Training and race day both call ``calculate_race`` with float32 base rows, so a stored
base row and a fresh one give the same result.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from make_features.asof_history.contract import (
    AGAINST_BEST,
    ASOF_COLUMNS,
    BASE_COLUMNS,
    FIELD_COLUMNS,
    FRONT_THRESHOLD,
    RELATIVE_NAMES,
)
from make_features.asof_history.history import BoolArray, FloatArray
from make_features.asof_history.market import HoldReason, read_market
from make_features.asof_history.source import QuinellaQuotes, WinPlaceQuotes

_POSITION = {column.name: index for index, column in enumerate(BASE_COLUMNS)}
_RELATIVE = np.array([_POSITION[name] for name in RELATIVE_NAMES])
_BEST = np.array([_POSITION[name] for name in AGAINST_BEST])
_EARLY = _POSITION["early_rel"]


@dataclass(frozen=True)
class RaceFeatures:
    """Hold the complete feature rows of one race's runners.

    ``runners`` marks the given card rows; ``values`` follows ``contract.ASOF_COLUMNS``. The
    quinella fields are those of ``market.RaceMarket``.
    """

    runners: BoolArray
    published_minute: int
    values: npt.NDArray[np.float32]
    quinella_minute: int
    quinella_odds: FloatArray


def calculate_race(
    base: npt.NDArray[np.float32],
    numbers: FloatArray,
    start_minute: int,
    win_place: WinPlaceQuotes,
    quinella: QuinellaQuotes,
) -> RaceFeatures | HoldReason:
    """Join the base rows of one complete card with its market at freeze."""
    if base.shape != (len(numbers), len(BASE_COLUMNS)) or base.dtype != np.float32:
        raise ValueError("base rows must be float32 and cover the complete card")
    market = read_market(numbers, start_minute, win_place, quinella)
    if isinstance(market, str):
        return market
    rows = base[market.runners]
    values = np.concatenate((rows, _against_runners(rows), market.values), axis=1)
    assert values.shape[1] == len(ASOF_COLUMNS)
    return RaceFeatures(
        market.runners,
        market.published_minute,
        values.astype(np.float32),
        market.quinella_minute,
        market.quinella_odds,
    )


def _against_runners(base: npt.NDArray[np.float32]) -> FloatArray:
    rows = base.astype(np.float64)
    relative, best = rows[:, _RELATIVE], rows[:, _BEST]
    known = np.isfinite(relative)
    size = known.sum(axis=0)
    mean = np.divide(
        np.where(known, relative, 0.0).sum(axis=0),
        size,
        out=np.full(len(_RELATIVE), np.nan),
        where=size > 0,
    )
    top = np.where(np.isfinite(best), best, -np.inf).max(axis=0)
    count = len(rows)
    front = np.count_nonzero(base[:, _EARLY] < np.float32(FRONT_THRESHOLD))
    result = np.concatenate(
        (
            np.full((count, 1), float(count)),
            relative - mean,
            np.where(np.isfinite(best), best - top, np.nan),
            np.full((count, 1), float(front)),
        ),
        axis=1,
    )
    assert result.shape[1] == len(FIELD_COLUMNS)
    return result
