"""Blend an ordered top-three distribution with a predicted trio market.

The market prices sets of three horses, not their order. Each set therefore keeps the
order pattern of the win market, and the blend is a weighted product of the two ordered
distributions. The result is one distribution again. numpy only; no I/O.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import permutations

import numpy as np

from make_features.asof_history.combinations import runner_trios
from models.dataset.stage_arrays import FloatArray, offsets_of_sizes
from models.probability.conditional_logit import fit_conditional_logit
from models.probability.ordered_top3 import orders_from_trifecta
from models.probability.plackett_luce import OrderProbabilities

# A trio below this probability says nothing about the weights; its logarithm would.
_PROBABILITY_FLOOR = 1e-9


@dataclass(frozen=True)
class TrioMarketBlend:
    """Hold the exponents of the model and of the predicted trio market."""

    model: float
    market: float


@dataclass(frozen=True)
class TrioChoice:
    """Hold one finished race: the trios in ``runner_trios`` order and the one that won."""

    probabilities: FloatArray
    expected_payouts: FloatArray
    winner: int


def fit_trio_market_blend(races: Sequence[TrioChoice]) -> TrioMarketBlend:
    """Return the exponents that maximise the likelihood of the winning trios."""
    if not races:
        raise ValueError("a trio market blend needs at least one race")
    sizes = np.array([len(race.probabilities) for race in races], dtype=np.int64)
    offsets = offsets_of_sizes(sizes)
    probability = np.concatenate([race.probabilities for race in races])
    payouts = np.concatenate([race.expected_payouts for race in races])
    chosen = np.zeros(len(probability), dtype=np.bool_)
    chosen[offsets[:-1] + np.array([race.winner for race in races])] = True
    features = np.stack(
        (np.log(np.maximum(probability, _PROBABILITY_FLOOR)), -np.log(payouts)), axis=1
    )
    model, market = fit_conditional_logit(features, chosen, offsets)
    return TrioMarketBlend(model, market)


def blend_trio_market(
    orders: OrderProbabilities,
    market: OrderProbabilities,
    expected_payouts: FloatArray,
    blend: TrioMarketBlend,
) -> OrderProbabilities:
    """Return the blended distribution of one race.

    Args:
        orders: The distribution of the stage models.
        market: The distribution of the win market, which orders the horses of each trio.
        expected_payouts: The predicted payout of every trio, in ``runner_trios`` order.
        blend: The two exponents.

    Raises:
        ValueError: If the sizes disagree or a payout is not positive.
    """
    size = len(orders.exacta)
    trios = runner_trios(size)
    if market.trifecta.shape != orders.trifecta.shape or expected_payouts.shape != trios[0].shape:
        raise ValueError("a trio blend needs the same horses on both sides")
    if not np.all(np.isfinite(expected_payouts) & (expected_payouts > 0)):
        raise ValueError("expected trio payouts must be positive")
    # The payouts need no normalisation: a common factor cancels at the end.
    log_blend = np.full(orders.trifecta.shape, -np.inf)
    with np.errstate(divide="ignore"):
        for order in permutations(trios):
            within = market.trifecta[order] / market.trio[order]
            log_blend[order] = blend.model * np.log(orders.trifecta[order])
            log_blend[order] += blend.market * np.log(within / expected_payouts)
    blended = np.exp(log_blend - log_blend.max())
    return orders_from_trifecta(blended / blended.sum())


__all__ = ["TrioChoice", "TrioMarketBlend", "blend_trio_market", "fit_trio_market_blend"]
