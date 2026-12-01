"""Solve the race-local joint Kelly allocation without I/O."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from numbers import Real
from typing import Literal

import numpy as np
import numpy.typing as npt

type FloatArray = npt.NDArray[np.float64]

_KKT_TOLERANCE = 1e-9
_MIN_WEIGHT = 1e-12
_MAX_ITERATIONS = 100_000


@dataclass(frozen=True)
class RaceOutcomeDistribution:
    """Hold validated top-three outcome probabilities for one race.

    ``trifecta[first, second, third]`` is the probability that the horses at
    those indices finish first through third in that order. ``place_top_n`` is
    the number of positions that constitute a place bet for the race.
    """

    horse_numbers: tuple[str, ...]
    trifecta: FloatArray
    place_top_n: Literal[2, 3]

    def __post_init__(self) -> None:
        """Validate and defensively copy the outcome distribution."""
        horse_numbers = tuple(self.horse_numbers)
        if len(horse_numbers) < 3:
            raise ValueError("horse_numbers must contain at least three horses")
        if len(set(horse_numbers)) != len(horse_numbers):
            raise ValueError("horse_numbers must not contain duplicates")
        for horse_number in horse_numbers:
            _validate_horse_number(horse_number)
        if self.place_top_n not in (2, 3):
            raise ValueError("place_top_n must be 2 or 3")

        try:
            trifecta = np.asarray(self.trifecta, dtype=np.float64)
        except (TypeError, ValueError) as exc:
            raise ValueError("trifecta must be a numeric array") from exc
        expected_shape = (len(horse_numbers),) * 3
        if trifecta.shape != expected_shape:
            raise ValueError("trifecta shape must match horse_numbers")
        if not np.all(np.isfinite(trifecta)):
            raise ValueError("trifecta must contain only finite values")
        if np.any(trifecta < 0.0):
            raise ValueError("trifecta probabilities must not be negative")
        if abs(float(np.sum(trifecta)) - 1.0) > _KKT_TOLERANCE:
            raise ValueError("trifecta probabilities must sum to one")
        if _has_positive_repeated_horse_outcome(trifecta):
            raise ValueError("trifecta must not assign probability to repeated horses")

        copied = trifecta.copy()
        copied.setflags(write=False)
        object.__setattr__(self, "horse_numbers", horse_numbers)
        object.__setattr__(self, "trifecta", copied)


def outcome_probability(
    distribution: RaceOutcomeDistribution, horse_number: str, *, top_n: int
) -> float:
    """Return the probability that a horse finishes in the first ``top_n`` places."""
    horse_index = _horse_index(distribution, horse_number)
    if top_n not in (1, 2, 3):
        raise ValueError("top_n must be between 1 and 3")
    probability = float(np.sum(distribution.trifecta[horse_index, :, :]))
    if top_n >= 2:
        probability += float(np.sum(distribution.trifecta[:, horse_index, :]))
    if top_n >= 3:
        probability += float(np.sum(distribution.trifecta[:, :, horse_index]))
    return probability


def outcome_payout_multipliers(
    distribution: RaceOutcomeDistribution,
    *,
    horse_numbers: tuple[str, ...],
    top_ns: tuple[int, ...],
    payout_multipliers: tuple[float, ...],
) -> FloatArray:
    """Return outcome-indexed gross payouts for win and place-style bets."""
    if not (len(horse_numbers) == len(top_ns) == len(payout_multipliers) and horse_numbers):
        raise ValueError("payout inputs must have the same non-zero length")
    payouts = np.zeros((*distribution.trifecta.shape, len(horse_numbers)), dtype=np.float64)
    for bet_index, (horse_number, top_n, multiplier) in enumerate(
        zip(horse_numbers, top_ns, payout_multipliers, strict=True)
    ):
        horse_index = _horse_index(distribution, horse_number)
        if top_n not in (1, 2, 3):
            raise ValueError("top_ns must contain values between 1 and 3")
        if (
            isinstance(multiplier, bool)
            or not isinstance(multiplier, Real)
            or not isfinite(float(multiplier))
            or multiplier < 0.0
        ):
            raise ValueError("payout_multipliers must be finite and non-negative")
        payouts[horse_index, :, :, bet_index] = multiplier
        if top_n >= 2:
            payouts[:, horse_index, :, bet_index] = multiplier
        if top_n >= 3:
            payouts[:, :, horse_index, bet_index] = multiplier
    return payouts


def solve_joint_kelly(
    distribution: RaceOutcomeDistribution,
    payout_multipliers: npt.ArrayLike,
    *,
    tolerance: float = _KKT_TOLERANCE,
    max_iterations: int = _MAX_ITERATIONS,
) -> FloatArray:
    """Return optimal non-cash fractions for the supplied race bets.

    ``payout_multipliers`` has shape ``distribution.trifecta.shape + (bets,)``.
    Each last-axis value is the gross return multiplier for that bet in the
    corresponding outcome. The remaining portfolio fraction is held as cash.

    Raises:
        RuntimeError: If the multiplicative updates do not meet the KKT
            conditions within ``max_iterations``.
        ValueError: If solver settings or payout multipliers are invalid.
    """
    _validate_tolerance(tolerance)
    _validate_max_iterations(max_iterations)
    payouts = _validated_payouts(distribution, payout_multipliers)
    probabilities, asset_payouts = _positive_outcome_assets(distribution, payouts)
    weights = np.full(asset_payouts.shape[1], 1.0 / asset_payouts.shape[1], dtype=np.float64)

    for _ in range(max_iterations):
        gradients = _asset_gradients(probabilities, asset_payouts, weights)
        updated = weights * gradients
        updated[updated < _MIN_WEIGHT] = 0.0
        total = float(np.sum(updated))
        if total <= 0.0 or not isfinite(total):
            raise RuntimeError("joint Kelly solver produced invalid portfolio weights")
        weights = updated / total
        if _kkt_satisfied(probabilities, asset_payouts, weights, tolerance):
            return weights[1:].copy()

    raise RuntimeError("joint Kelly solver did not converge within max_iterations")


def check_joint_kelly_kkt(
    distribution: RaceOutcomeDistribution,
    payout_multipliers: npt.ArrayLike,
    bet_fractions: npt.ArrayLike,
    *,
    tolerance: float = _KKT_TOLERANCE,
) -> None:
    """Raise ValueError unless the fractions satisfy the joint Kelly KKT conditions."""
    _validate_tolerance(tolerance)
    payouts = _validated_payouts(distribution, payout_multipliers)
    bet_weights = _validated_bet_fractions(bet_fractions, payouts.shape[-1], tolerance)
    probabilities, asset_payouts = _positive_outcome_assets(distribution, payouts)
    cash_weight = 1.0 - float(np.sum(bet_weights))
    weights = np.concatenate((np.asarray([max(cash_weight, 0.0)]), bet_weights))

    try:
        gradients = _asset_gradients(probabilities, asset_payouts, weights)
    except ValueError as exc:
        raise ValueError("fractions leave non-positive wealth in an outcome") from exc
    if not _kkt_satisfied(probabilities, asset_payouts, weights, tolerance, gradients=gradients):
        raise ValueError("fractions do not satisfy the joint Kelly KKT conditions")


def _validated_payouts(
    distribution: RaceOutcomeDistribution, payout_multipliers: npt.ArrayLike
) -> FloatArray:
    try:
        payouts = np.asarray(payout_multipliers, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError("payout_multipliers must be a numeric array") from exc
    expected_prefix = distribution.trifecta.shape
    if payouts.ndim != 4 or payouts.shape[:3] != expected_prefix or payouts.shape[3] < 1:
        raise ValueError("payout_multipliers must match the trifecta shape and include a bet")
    if not np.all(np.isfinite(payouts)) or np.any(payouts < 0.0):
        raise ValueError("payout_multipliers must be finite and non-negative")
    return payouts


def _positive_outcome_assets(
    distribution: RaceOutcomeDistribution, payouts: FloatArray
) -> tuple[FloatArray, FloatArray]:
    all_probabilities = distribution.trifecta.reshape(-1)
    positive = all_probabilities > 0.0
    probabilities = all_probabilities[positive]
    bet_payouts = payouts.reshape(-1, payouts.shape[-1])[positive]
    cash_payouts = np.ones((len(probabilities), 1), dtype=np.float64)
    return probabilities, np.concatenate((cash_payouts, bet_payouts), axis=1)


def _asset_gradients(
    probabilities: FloatArray, payouts: FloatArray, weights: FloatArray
) -> FloatArray:
    wealth = payouts @ weights
    if np.any(wealth <= 0.0) or not np.all(np.isfinite(wealth)):
        raise ValueError("portfolio has non-positive wealth")
    return (probabilities / wealth) @ payouts


def _kkt_satisfied(
    probabilities: FloatArray,
    payouts: FloatArray,
    weights: FloatArray,
    tolerance: float,
    *,
    gradients: FloatArray | None = None,
) -> bool:
    calculated_gradients = (
        _asset_gradients(probabilities, payouts, weights) if gradients is None else gradients
    )
    active = weights > 0.0
    return bool(
        np.all(np.abs(calculated_gradients[active] - 1.0) <= tolerance)
        and np.all(calculated_gradients[~active] <= 1.0 + tolerance)
    )


def _validated_bet_fractions(
    bet_fractions: npt.ArrayLike, count: int, tolerance: float
) -> FloatArray:
    try:
        fractions = np.asarray(bet_fractions, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError("bet_fractions must be a numeric array") from exc
    if fractions.ndim != 1 or len(fractions) != count:
        raise ValueError("bet_fractions must have one fraction for each bet")
    if not np.all(np.isfinite(fractions)) or np.any(fractions < 0.0):
        raise ValueError("bet_fractions must be finite and non-negative")
    if float(np.sum(fractions)) > 1.0 + tolerance:
        raise ValueError("bet_fractions must sum to at most one")
    return fractions


def _has_positive_repeated_horse_outcome(trifecta: FloatArray) -> bool:
    for horse_index in range(trifecta.shape[0]):
        if (
            np.any(trifecta[horse_index, horse_index, :] > 0.0)
            or np.any(trifecta[horse_index, :, horse_index] > 0.0)
            or np.any(trifecta[:, horse_index, horse_index] > 0.0)
        ):
            return True
    return False


def _horse_index(distribution: RaceOutcomeDistribution, horse_number: str) -> int:
    _validate_horse_number(horse_number)
    try:
        return distribution.horse_numbers.index(horse_number)
    except ValueError as exc:
        raise ValueError("horse_number is not in the outcome distribution") from exc


def _validate_horse_number(value: str) -> None:
    if not isinstance(value, str) or len(value) != 2 or not value.isdigit():
        raise ValueError("horse_numbers must contain two-digit strings")
    if not 1 <= int(value) <= 28:
        raise ValueError("horse_numbers must be between 01 and 28")


def _validate_tolerance(value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(float(value)):
        raise ValueError("tolerance must be a positive finite real number")
    if value <= 0.0:
        raise ValueError("tolerance must be a positive finite real number")


def _validate_max_iterations(value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX_ITERATIONS:
        raise ValueError(f"max_iterations must be between 1 and {_MAX_ITERATIONS}")


__all__ = [
    "RaceOutcomeDistribution",
    "check_joint_kelly_kkt",
    "outcome_payout_multipliers",
    "outcome_probability",
    "solve_joint_kelly",
]
