"""Score ordered top-three distributions race by race, and sum calibration by band."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import numpy as np

from models.dataset.stage_arrays import FloatArray
from models.probability.plackett_luce import OrderProbabilities

# Exacta and trifecta losses are the sums of the first two and of the first three stages.
LOSS_NAMES: Final = ("first", "second", "third", "quinella", "trio")


def top3_losses(orders: OrderProbabilities, placed: tuple[int, int, int]) -> FloatArray:
    """Return the log losses of one race's result, in ``LOSS_NAMES`` order.

    ``placed`` holds the positions of the first, second and third horse. The second loss
    is conditional on the winner and the third on the first two.
    """
    first, second, third = placed
    order = orders.trifecta[first, second, third]
    # Every other probability below is at least as large.
    if not order > 0:
        raise ValueError("a result has no probability")
    win = orders.exacta[first].sum()
    pair = orders.exacta[first, second]
    pool = (orders.quinella[first, second], orders.trio[first, second, third])
    return -np.log(np.array([win, pair / win, order / pair, *pool]))


class BandTotals:
    """Sum named values over the bands of a probability.

    Bands are closed on the left and open on the right; the last one also holds its upper
    edge. The bands must start at zero and end at one.
    """

    def __init__(self, edges: Sequence[float], names: Sequence[str]) -> None:
        self._edges = np.asarray(edges, dtype=np.float64)
        if (
            len(self._edges) < 2
            or np.any(np.diff(self._edges) <= 0)
            or self._edges[0] != 0
            or self._edges[-1] != 1
        ):
            raise ValueError("probability bands must rise from zero to one")
        self._names = tuple(names)
        self._counts = np.zeros(len(self._edges) - 1, dtype=np.int64)
        self._sums = np.zeros((len(self._names), len(self._edges) - 1))

    def add(self, probabilities: FloatArray, *values: FloatArray) -> None:
        """Add rows: the probability that picks the band, then one array per name."""
        if len(values) != len(self._names):
            raise ValueError("band totals need one array per name")
        bands = np.searchsorted(self._edges, probabilities, side="right") - 1
        # A sum of probabilities may exceed one by rounding.
        bands = np.minimum(bands, len(self._counts) - 1)
        self._counts += np.bincount(bands, minlength=len(self._counts))
        for total, value in zip(self._sums, values, strict=True):
            total += np.bincount(bands, value, minlength=len(self._counts))

    def report(self) -> list[dict[str, object]]:
        """Return the count and the mean of each named value in every band."""
        result: list[dict[str, object]] = []
        for band, count in enumerate(self._counts.tolist()):
            row: dict[str, object] = {
                "lower": float(self._edges[band]),
                "upper": float(self._edges[band + 1]),
                "count": count,
            }
            for name, total in zip(self._names, self._sums, strict=True):
                row[name] = float(total[band] / count) if count else None
            result.append(row)
        return result


__all__ = ["LOSS_NAMES", "BandTotals", "top3_losses"]
