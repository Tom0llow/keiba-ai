"""Turn predicted final odds into the payout to expect when a combination wins.

A regression of log odds predicts a typical price. The combinations that win paid less
than that on average, and by a different share at short and at long odds. The ratio of
paid to predicted returns of past winners, by band of predicted odds, corrects both.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from models.dataset.stage_arrays import FloatArray


@dataclass(frozen=True)
class PayoutRatio:
    """Hold one ratio per band of predicted odds.

    ``edges`` are the inner band limits in log odds; a value on an edge belongs to the band
    above it. The outer bands are open. ``hits`` counts the winners behind each ratio.
    """

    edges: tuple[float, ...]
    ratios: tuple[float, ...]
    hits: tuple[int, ...]

    def __post_init__(self) -> None:
        """Reject bands that do not rise, and ratios that are not positive."""
        if len(self.ratios) != len(self.edges) + 1 or len(self.hits) != len(self.ratios):
            raise ValueError("a payout ratio needs one ratio and one count per band")
        if not np.all(np.isfinite(self.edges)) or any(a >= b for a, b in pairwise(self.edges)):
            raise ValueError("payout ratio edges must be finite and strictly increasing")
        if not np.all(np.isfinite(self.ratios)) or min(self.ratios) <= 0 or min(self.hits) < 1:
            raise ValueError("payout ratios must be positive and rest on at least one winner")

    def apply(self, odds: FloatArray) -> FloatArray:
        """Return the expected payout for predicted final odds, which must be positive."""
        return np.asarray(odds * np.array(self.ratios)[_bands(odds, self.edges)])


def fit_payout_ratio(odds: FloatArray, payouts: FloatArray, *, bands: int) -> PayoutRatio:
    """Fit the ratio on winning combinations, in bands with equal numbers of winners.

    Args:
        odds: The predicted final odds of each winning combination.
        payouts: What each of them paid on a stake of one.
        bands: The number of bands, at least one.

    Raises:
        ValueError: If a value is not positive, or the winners do not fill distinct bands.
    """
    if bands < 1 or odds.shape != payouts.shape or odds.ndim != 1:
        raise ValueError("payout ratios need one payout per predicted value and a band")
    if not np.all(np.isfinite(odds) & (odds > 0) & np.isfinite(payouts) & (payouts > 0)):
        raise ValueError("payout ratios need positive odds and payouts")
    if len(odds) < bands:
        raise ValueError("payout ratios need a winner in every band")
    edges = np.quantile(np.log(odds), np.linspace(0, 1, bands + 1)[1:-1])
    band = _bands(odds, tuple(edges.tolist()))
    hits = np.bincount(band, minlength=bands)
    if np.any(hits == 0):
        raise ValueError("payout ratios need a winner in every band")
    paid, predicted = (np.bincount(band, values, minlength=bands) for values in (payouts, odds))
    return PayoutRatio(
        tuple(edges.tolist()), tuple((paid / predicted).tolist()), tuple(hits.tolist())
    )


def _bands(odds: FloatArray, edges: tuple[float, ...]) -> np.ndarray:
    return np.digitize(np.log(odds), np.array(edges))


__all__ = ["PayoutRatio", "fit_payout_ratio"]
