"""Correct the expected value of a ticket with what earlier tickets paid (ADR-061, ADR-063).

Tickets chosen for a high expected value gather overestimated probabilities and odds. The
curve ``S = exp(a + b log R)`` is fitted on past tickets and says how much of ``R`` is left.
numpy only; no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from models.dataset.stage_arrays import FloatArray

_MAX_ITERATIONS = 100
_MAX_STEP_HALVINGS = 40
_STEP_TOLERANCE = 1e-12
_ROUNDING_SLACK = 1e-12


@dataclass(frozen=True)
class ValueCurve:
    """Hold one curve and the number of tickets it was fitted on."""

    intercept: float
    slope: float
    tickets: int

    def __post_init__(self) -> None:
        """Reject a curve that no fit can return."""
        if not np.all(np.isfinite((self.intercept, self.slope))) or self.tickets < 1:
            raise ValueError("a value curve needs finite coefficients and at least one ticket")

    def apply(self, expected_values: FloatArray) -> FloatArray:
        """Return the corrected expected value of tickets with positive ``R``."""
        return np.asarray(np.exp(self.intercept + self.slope * np.log(expected_values)))


def fit_value_curve(
    expected_values: FloatArray, expected_payouts: FloatArray, returns: FloatArray
) -> ValueCurve:
    """Maximise the log-link Poisson likelihood with the weights ``1 / expected_payouts``.

    Args:
        expected_values: ``R`` of each ticket, positive.
        expected_payouts: The expected payout of each ticket, positive.
        returns: What each ticket returned per yen; zero for a loser. Refunded tickets do
            not belong here.

    Raises:
        ValueError: If a value is out of range, no ticket won, all tickets have the same
            expected value, or Newton's method does not converge.
    """
    if not (expected_values.shape == expected_payouts.shape == returns.shape) or not len(returns):
        raise ValueError("a value curve needs one payout and one return per ticket")
    if not np.all(np.isfinite(expected_values) & (expected_values > 0)) or not np.all(
        np.isfinite(expected_payouts) & (expected_payouts > 0)
    ):
        raise ValueError("expected values and payouts must be positive")
    if not np.all(np.isfinite(returns) & (returns >= 0)) or not np.any(returns > 0):
        raise ValueError("a value curve needs non-negative returns and a winner")
    if expected_values.min() == expected_values.max():
        raise ValueError("tickets with one expected value do not determine a curve")
    log_value = np.log(expected_values)
    weights = 1 / expected_payouts
    # Centring keeps the two coefficients apart; the intercept is moved back at the end.
    centre = float(np.average(log_value, weights=weights))
    features = np.stack((np.ones(len(returns)), log_value - centre), axis=1)
    theta = np.array([np.log(np.average(returns, weights=weights)), 0.0])
    likelihood = _log_likelihood(theta, features, weights, returns)
    for _ in range(_MAX_ITERATIONS):
        mean = np.exp(features @ theta)
        gradient = features.T @ (weights * (returns - mean))
        curvature = (features.T * (weights * mean)) @ features
        step = np.linalg.solve(curvature, gradient)
        for _ in range(_MAX_STEP_HALVINGS):
            candidate = _log_likelihood(theta + step, features, weights, returns)
            if candidate >= likelihood - _ROUNDING_SLACK * max(1.0, abs(likelihood)):
                break
            step = step / 2
        else:
            raise ValueError("the value curve found no better step")
        theta, likelihood = theta + step, candidate
        if float(np.abs(step).max()) < _STEP_TOLERANCE:
            slope = float(theta[1])
            return ValueCurve(float(theta[0]) - slope * centre, slope, len(returns))
    raise ValueError("the value curve did not converge")


def _log_likelihood(
    theta: FloatArray, features: FloatArray, weights: FloatArray, returns: FloatArray
) -> float:
    score = features @ theta
    with np.errstate(over="ignore"):
        value = float(np.sum(weights * (returns * score - np.exp(score))))
    return value if np.isfinite(value) else -np.inf


__all__ = ["ValueCurve", "fit_value_curve"]
