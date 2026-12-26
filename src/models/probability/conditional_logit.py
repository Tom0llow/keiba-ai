"""Fit and apply conditional logits: one chosen horse per race, probabilities by softmax.

A race owns the rows ``offsets[r]:offsets[r + 1]``. numpy only; no I/O. ``market_blend``
solves the same problem for two padded features and serves the operating PL path; this
module takes one to three features over a full period of races and leaves that one alone.
"""

from __future__ import annotations

import numpy as np

from models.dataset.stage_arrays import BoolArray, FloatArray, IntArray

_MAX_ITERATIONS = 100
_MAX_STEP_HALVINGS = 30
_ROUNDING_SLACK = 1e-12
GRADIENT_TOLERANCE = 1e-10
# As in market_blend: when one side always wins, the likelihood has no maximum. The gradient
# then vanishes together with the curvature, so a small gradient alone proves nothing.
_MIN_CURVATURE = 1e-6


class ConditionalLogitError(ValueError):
    """Indicate that the races do not determine finite coefficients."""


def race_softmax(scores: FloatArray, offsets: IntArray) -> FloatArray:
    """Return the probability of each row within its race."""
    starts, sizes = offsets[:-1], np.diff(offsets)
    shifted = np.exp(scores - np.repeat(np.maximum.reduceat(scores, starts), sizes))
    return np.asarray(shifted / np.repeat(np.add.reduceat(shifted, starts), sizes))


def race_log_softmax(scores: FloatArray, offsets: IntArray) -> FloatArray:
    """Return the log probability of each row within its race, finite for finite scores."""
    starts, sizes = offsets[:-1], np.diff(offsets)
    shifted = scores - np.repeat(np.maximum.reduceat(scores, starts), sizes)
    total = np.log(np.add.reduceat(np.exp(shifted), starts))
    return np.asarray(shifted - np.repeat(total, sizes))


def chosen_log_loss(
    log_probabilities: FloatArray, chosen: BoolArray, offsets: IntArray
) -> FloatArray:
    """Return minus the log probability of each race's one chosen row."""
    _require_one_choice(chosen, offsets)
    return -log_probabilities[chosen]


def fit_conditional_logit(
    features: FloatArray, chosen: BoolArray, offsets: IntArray
) -> tuple[float, ...]:
    """Return the coefficients that maximise the mean log-likelihood of the chosen rows.

    Newton's method starts at ``(1, 0, ...)`` and halves a step that lowers the likelihood.

    Raises:
        ConditionalLogitError: If the features separate the chosen rows or are collinear
            within races, so that no unique finite maximum exists.
        ValueError: If the shapes disagree or a race has no single chosen row.
    """
    if features.ndim != 2 or features.shape != (len(chosen), features.shape[1]):
        raise ValueError("features must have one row per horse")
    if not np.all(np.isfinite(features)):
        raise ValueError("conditional logit features must be finite")
    _require_one_choice(chosen, offsets)
    theta = np.zeros(features.shape[1])
    theta[0] = 1.0
    value, gradient, curvature = _derivatives(theta, features, chosen, offsets)
    for _ in range(_MAX_ITERATIONS):
        if float(np.linalg.eigvalsh(curvature)[0]) < _MIN_CURVATURE:
            raise ConditionalLogitError("the races do not determine the coefficients")
        if float(np.abs(gradient).max()) < GRADIENT_TOLERANCE:
            return tuple(theta.tolist())
        step = np.linalg.solve(curvature, gradient)
        for _ in range(_MAX_STEP_HALVINGS):
            candidate = _derivatives(theta + step, features, chosen, offsets)
            if candidate[0] >= value - _ROUNDING_SLACK * max(1.0, abs(value)):
                break
            step = step / 2
        else:
            raise ConditionalLogitError("the conditional logit found no better step")
        theta = theta + step
        value, gradient, curvature = candidate
    raise ConditionalLogitError("the conditional logit did not converge")


def _derivatives(
    theta: FloatArray, features: FloatArray, chosen: BoolArray, offsets: IntArray
) -> tuple[float, FloatArray, FloatArray]:
    """Return the mean log-likelihood, its gradient and its negative Hessian."""
    races, starts, sizes = len(offsets) - 1, offsets[:-1], np.diff(offsets)
    log_probability = race_log_softmax(features @ theta, offsets)
    probability = np.exp(log_probability)[:, None]
    mean = np.add.reduceat(probability * features, starts, axis=0)
    centred = features - np.repeat(mean, sizes, axis=0)
    gradient = centred[chosen].sum(axis=0) / races
    curvature = (centred * probability).T @ centred / races
    return float(log_probability[chosen].sum() / races), gradient, curvature


def _require_one_choice(chosen: BoolArray, offsets: IntArray) -> None:
    if chosen.dtype != np.bool_ or chosen.shape != (int(offsets[-1]),):
        raise ValueError("chosen must mark rows")
    if np.any(np.add.reduceat(chosen.astype(np.int64), offsets[:-1]) != 1):
        raise ValueError("every race needs exactly one chosen row")


__all__ = [
    "ConditionalLogitError",
    "chosen_log_loss",
    "fit_conditional_logit",
    "race_log_softmax",
    "race_softmax",
]
