"""Combine first, second and third place into one ordered top-three distribution.

Every probability of a bet type is a sum over this one table, so the types never
contradict each other (ADR-062). numpy only; no I/O.
"""

from __future__ import annotations

from itertools import permutations

import numpy as np

from models.dataset.stage_arrays import FloatArray
from models.probability.plackett_luce import MarginalProbabilities, OrderProbabilities

_NORMALIZATION_TOLERANCE = 1e-9


def combine_stages(
    win: FloatArray, second_scores: FloatArray, third_scores: FloatArray
) -> OrderProbabilities:
    """Return every ordered and unordered top-three probability of one race.

    ``P(i, j, k) = win[i] * softmax(second_scores[i])[j] * softmax(third_scores)[k]``, where
    the second softmax leaves out ``i`` and the third leaves out ``i`` and ``j``.

    Args:
        win: The win probability of each horse; they sum to one.
        second_scores: Row ``i`` scores every horse as the second behind the winner ``i``.
            The diagonal is ignored and may be NaN.
        third_scores: The score of each horse as the third, whoever came first and second.
    """
    size = len(win)
    if size < 3:
        raise ValueError("a top-three distribution needs at least three horses")
    if second_scores.shape != (size, size) or third_scores.shape != (size,):
        raise ValueError("stage scores must cover every horse")
    itself = np.eye(size, dtype=np.bool_)
    if (
        not np.all(np.isfinite(win))
        or not np.all(np.isfinite(second_scores[~itself]))
        or not np.all(np.isfinite(third_scores))
    ):
        raise ValueError("stage probabilities and scores must be finite")
    if np.any(win < 0) or abs(float(win.sum()) - 1.0) > _NORMALIZATION_TOLERANCE:
        raise ValueError("win probabilities must be a distribution")

    second = np.where(itself, -np.inf, second_scores)
    exacta = win[:, None] * _softmax(second)
    # Row (i, j) scores the third horse; subtracting a common sum would lose small fields.
    blocked = itself[:, None, :] | itself[None, :, :]
    third = _softmax(np.where(blocked, -np.inf, third_scores))
    return _orders(exacta, exacta[:, :, None] * np.where(itself[:, :, None], 0.0, third))


def expand_win_strengths(
    win: FloatArray, second: FloatArray, third: FloatArray
) -> OrderProbabilities:
    """Combine stages whose second place does not depend on who won.

    ``second`` and ``third`` hold one log strength per horse.
    """
    return combine_stages(win, np.broadcast_to(second, (len(win), len(win))), third)


def orders_from_trifecta(trifecta: FloatArray) -> OrderProbabilities:
    """Return every probability of a complete ordered top-three distribution.

    Raises:
        ValueError: If the table is not a distribution over three distinct horses.
    """
    size = len(trifecta)
    if trifecta.shape != (size, size, size) or not np.all(np.isfinite(trifecta)):
        raise ValueError("an ordered top-three table must be a finite cube")
    itself = np.eye(size, dtype=np.bool_)
    repeated = itself[:, None, :] | itself[None, :, :] | itself[:, :, None]
    if (
        np.any(trifecta < 0)
        or np.any(trifecta[repeated] != 0)
        or abs(float(trifecta.sum()) - 1.0) > _NORMALIZATION_TOLERANCE
    ):
        raise ValueError("an ordered top-three table must be a distribution of distinct horses")
    return _orders(trifecta.sum(axis=2), trifecta)


def _orders(exacta: FloatArray, trifecta: FloatArray) -> OrderProbabilities:
    trio = np.zeros_like(trifecta)
    for axes in permutations(range(3)):
        trio += trifecta.transpose(axes)
    return OrderProbabilities(
        exacta=exacta,
        trifecta=trifecta,
        quinella=exacta + exacta.T,
        # Both horses finish in the first three, with any third horse.
        wide=trio.sum(axis=2),
        trio=trio,
    )


def top3_marginals(orders: OrderProbabilities) -> MarginalProbabilities:
    """Return the win, top-two and top-three probability of each horse."""
    win = orders.trifecta.sum(axis=(1, 2))
    top2 = win + orders.trifecta.sum(axis=(0, 2))
    return MarginalProbabilities(win, top2, top2 + orders.trifecta.sum(axis=(0, 1)))


def _softmax(scores: FloatArray) -> FloatArray:
    """Return the softmax over the last axis; a row without a finite score is NaN-free zero."""
    peak = scores.max(axis=-1, keepdims=True)
    strengths = np.exp(scores - np.where(np.isfinite(peak), peak, 0.0))
    total = strengths.sum(axis=-1, keepdims=True)
    return np.asarray(np.divide(strengths, total, out=np.zeros_like(strengths), where=total > 0))


__all__ = ["combine_stages", "expand_win_strengths", "orders_from_trifecta", "top3_marginals"]
