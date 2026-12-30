"""Score ordered top-three distributions race by race, and sum calibration by band."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

import numpy as np

from models.dataset.stage_arrays import BoolArray, FloatArray
from models.evaluation.probability_metrics import paired_bootstrap_comparison
from models.probability.ordered_top3 import top3_marginals
from models.probability.plackett_luce import OrderProbabilities

# Exacta and trifecta losses are the sums of the first two and of the first three stages.
LOSS_NAMES: Final = ("first", "second", "third", "quinella", "trio")
MARGINAL_VALUES: Final = ("win", "top2", "top3", "actual_win", "actual_top2", "actual_top3")
TICKET_POOLS: Final = ("quinella", "wide", "trio")


@dataclass(frozen=True)
class BootstrapSettings:
    """Hold the paired bootstrap over races."""

    resamples: int
    seed: int
    confidence: float


@dataclass
class RaceLosses:
    """Collect the losses of every method, race by race."""

    years: list[int]
    methods: dict[str, list[FloatArray]]

    @classmethod
    def empty(cls, methods: Sequence[str]) -> RaceLosses:
        """Return a collection without races."""
        return cls([], {name: [] for name in methods})

    def add(self, year: int, losses: Mapping[str, FloatArray]) -> None:
        """Add one race with the losses of every method."""
        self.years.append(year)
        for name, values in losses.items():
            self.methods[name].append(values)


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


def placed_positions(finish: np.ndarray) -> tuple[int, int, int]:
    """Return the rows of the first, second and third horse of a race that has one of each."""
    first, second, third = (int(np.flatnonzero(finish == place)[0]) for place in (1, 2, 3))
    return first, second, third


def add_marginals(bands: BandTotals, orders: OrderProbabilities, finish: np.ndarray) -> None:
    """Add every horse of one race to bands with ``MARGINAL_VALUES``."""
    marginals = top3_marginals(orders)
    actual = [((finish >= 1) & (finish <= last)).astype(np.float64) for last in (1, 2, 3)]
    bands.add(marginals.win, marginals.win, marginals.top2, marginals.top3, *actual)


def add_tickets(
    tickets: Mapping[str, BandTotals], orders: OrderProbabilities, placed: tuple[int, int, int]
) -> None:
    """Add every pair and trio of one race once, with its hit, to one total per pool."""
    size = len(orders.exacta)
    low, high = np.triu_indices(size, 1)
    first_two = np.isin(low, placed[:2]) & np.isin(high, placed[:2])
    first_three = np.isin(low, placed) & np.isin(high, placed)
    tickets["quinella"].add(
        orders.quinella[low, high], orders.quinella[low, high], first_two.astype(np.float64)
    )
    tickets["wide"].add(
        orders.wide[low, high], orders.wide[low, high], first_three.astype(np.float64)
    )
    a, b, c = np.indices((size, size, size)).reshape(3, -1)
    rising = (a < b) & (b < c)
    a, b, c = a[rising], b[rising], c[rising]
    hit = np.isin(a, placed) & np.isin(b, placed) & np.isin(c, placed)
    probability = orders.trio[a, b, c]
    tickets["trio"].add(probability, probability, hit.astype(np.float64))


def loss_report(losses: RaceLosses, method: str, bootstrap: BootstrapSettings) -> dict[str, object]:
    """Return the mean losses by year and pooled, and ``method`` against every other one."""
    years = np.array(losses.years, dtype=np.int64)
    if not len(years):
        return {"races": 0, "pooled": None, "by_year": [], "differences": []}
    values = {name: np.stack(rows) for name, rows in losses.methods.items()}
    return {
        "races": len(years),
        "pooled": mean_losses(values, np.ones(len(years), dtype=np.bool_)),
        "by_year": [
            {
                "year": year,
                "races": int(np.count_nonzero(years == year)),
                "losses": mean_losses(values, years == year),
            }
            for year in sorted(set(years.tolist()))
        ],
        "differences": [
            {
                "method": method,
                "baseline": name,
                "loss": loss,
                **paired_difference(values[method][:, column], values[name][:, column], bootstrap),
            }
            for name in losses.methods
            if name != method
            for column, loss in enumerate(LOSS_NAMES)
        ],
    }


def mean_losses(
    values: Mapping[str, FloatArray], selected: BoolArray
) -> dict[str, dict[str, float]]:
    """Return each method's mean losses over the selected races."""
    return {
        name: dict(zip(LOSS_NAMES, table[selected].mean(axis=0).tolist(), strict=True))
        for name, table in values.items()
    }


def paired_difference(
    method: FloatArray, baseline: FloatArray, bootstrap: BootstrapSettings
) -> dict[str, object]:
    """Return the mean paired difference and its interval over races, not over seeds."""
    comparison = paired_bootstrap_comparison(
        method,
        baseline,
        resamples=bootstrap.resamples,
        seed=bootstrap.seed,
        confidence=bootstrap.confidence,
    )
    return {
        "mean_difference": comparison.mean_difference,
        "interval_lower": comparison.confidence_interval_lower,
        "interval_upper": comparison.confidence_interval_upper,
    }


def ratio_interval(
    numerators: FloatArray, denominators: FloatArray, bootstrap: BootstrapSettings
) -> tuple[float, float]:
    """Return the interval of a ratio of sums when whole races are resampled."""
    if numerators.shape != denominators.shape or not len(numerators):
        raise ValueError("a ratio interval needs one pair of values per race")
    rng = np.random.default_rng(bootstrap.seed)
    ratios = np.empty(bootstrap.resamples)
    for index in range(bootstrap.resamples):
        drawn = rng.integers(0, len(numerators), len(numerators))
        ratios[index] = numerators[drawn].sum() / denominators[drawn].sum()
    tail = (1 - bootstrap.confidence) / 2
    lower, upper = np.quantile(ratios, [tail, 1 - tail]).tolist()
    return lower, upper


__all__ = [
    "LOSS_NAMES",
    "MARGINAL_VALUES",
    "TICKET_POOLS",
    "BandTotals",
    "BootstrapSettings",
    "RaceLosses",
    "add_marginals",
    "add_tickets",
    "loss_report",
    "mean_losses",
    "paired_difference",
    "placed_positions",
    "ratio_interval",
    "top3_losses",
]
