"""Solve the race-local joint Kelly allocation without I/O."""

from __future__ import annotations

from dataclasses import dataclass
from math import fsum, isfinite
from numbers import Real
from typing import Literal

import numpy as np
import numpy.typing as npt

type FloatArray = npt.NDArray[np.float64]

_KKT_TOLERANCE = 1e-9
_MIN_WEIGHT = 1e-12
_MAX_ITERATIONS = 100_000
_MAX_REFINEMENT_ITERATIONS = 1_000
_ARMIJO_COEFFICIENT = 1e-4
_MIN_STEP = 1e-16
_LSTSQ_RCOND = 1e-15
_FLOAT_EPSILON = np.finfo(np.float64).eps
_GROWTH_RESOLUTION_FACTOR = 64.0
_CASH_BISECTION_STEPS = 200
_STEP_BOUND_TIE_FACTOR = 8.0
# Multiplicative updates before each attempt to refine an outcome allocation.
_OUTCOME_UPDATES = (30, 300, 3_000, 30_000)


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
    max_refinement_iterations: int = _MAX_REFINEMENT_ITERATIONS,
) -> FloatArray:
    """Return optimal non-cash fractions for the supplied race bets.

    ``payout_multipliers`` has shape ``distribution.trifecta.shape + (bets,)``.
    Each last-axis value is the gross return multiplier for that bet in the
    corresponding outcome. The remaining portfolio fraction is held as cash.

    Raises:
        RuntimeError: If the multiplicative updates and optional refinement do
            not meet the KKT conditions within their iteration limits.
        ValueError: If solver settings or payout multipliers are invalid.
    """
    _validate_tolerance(tolerance)
    _validate_max_iterations(max_iterations)
    _validate_max_refinement_iterations(max_refinement_iterations)
    payouts = _validated_payouts(distribution, payout_multipliers)
    probabilities, asset_payouts = _positive_outcome_assets(distribution, payouts)
    weights = np.full(asset_payouts.shape[1], 1.0 / asset_payouts.shape[1], dtype=np.float64)

    for _ in range(max_iterations):
        gradients = _asset_gradients(probabilities, asset_payouts, weights)
        updated = weights * gradients
        weights = _normalise_with_safe_pruning(probabilities, asset_payouts, updated)
        if _kkt_satisfied(probabilities, asset_payouts, weights, tolerance):
            return weights[1:].copy()

    refined_weights = _refine_joint_kelly(
        probabilities,
        asset_payouts,
        weights,
        tolerance=tolerance,
        max_iterations=max_refinement_iterations,
    )
    if refined_weights is not None:
        return refined_weights[1:].copy()
    raise RuntimeError("joint Kelly solver did not converge within max_iterations")


def solve_outcome_kelly(probabilities: npt.ArrayLike, payouts: npt.ArrayLike) -> FloatArray:
    """Return optimal fractions for bets on any finite set of outcomes (ADR-061).

    The conditions are those of ``solve_joint_kelly``; the input is not tied to win and place
    bets. A few multiplicative updates find the bets that matter and the refinement
    finishes, because a race with dozens of similar bets needs very many updates.

    Args:
        probabilities: One positive probability per outcome; they sum to one.
        payouts: One row per outcome and one column per bet with its gross return.

    Raises:
        RuntimeError: If no allocation meets the KKT conditions within the limits.
        ValueError: If the shapes disagree or a value is out of range.
    """
    chances = np.asarray(probabilities, dtype=np.float64)
    returns = np.asarray(payouts, dtype=np.float64)
    if chances.ndim != 1 or returns.ndim != 2 or len(returns) != len(chances):
        raise ValueError("payouts need one row per outcome")
    if not returns.shape[1]:
        raise ValueError("payouts must include a bet")
    if not np.all(np.isfinite(chances) & (chances > 0)):
        raise ValueError("outcome probabilities must be positive")
    if abs(float(np.sum(chances)) - 1.0) > _KKT_TOLERANCE:
        raise ValueError("outcome probabilities must sum to one")
    if not np.all(np.isfinite(returns)) or np.any(returns < 0.0):
        raise ValueError("payouts must be finite and non-negative")
    chances = chances / float(np.sum(chances))
    assets = np.concatenate((np.ones((len(chances), 1)), returns), axis=1)
    weights = np.full(assets.shape[1], 1.0 / assets.shape[1])
    done = 0
    for updates in _OUTCOME_UPDATES:
        for _ in range(updates - done):
            gradients = _asset_gradients(chances, assets, weights)
            weights = _normalise_with_safe_pruning(chances, assets, weights * gradients)
        done = updates
        refined = _refine_joint_kelly(
            chances,
            assets,
            weights,
            tolerance=_KKT_TOLERANCE,
            max_iterations=_MAX_REFINEMENT_ITERATIONS,
        )
        if refined is not None:
            return refined[1:].copy()
    raise RuntimeError("outcome Kelly solver did not converge")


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
    bet_weights = _validated_bet_fractions(bet_fractions, payouts.shape[-1])
    probabilities, asset_payouts = _positive_outcome_assets(distribution, payouts)
    cash_weight = 1.0 - fsum(float(weight) for weight in bet_weights)

    if cash_weight < _MIN_WEIGHT:
        weights = np.concatenate((np.asarray([max(cash_weight, 0.0)]), bet_weights))
        without_cash = _without_asset_if_safe(asset_payouts, weights, 0)
        if without_cash is not None and _kkt_satisfied(
            probabilities, asset_payouts, without_cash, tolerance
        ):
            return

    # The cash weight 1 - sum(f) is only known to within the rounding of the
    # fractions, so accept when the conditions hold for some cash in that interval.
    rounding = (len(bet_weights) + 1) * _FLOAT_EPSILON
    result = _kkt_holds_for_some_cash(
        probabilities,
        asset_payouts,
        bet_weights,
        low=max(cash_weight - rounding, 0.0),
        high=max(cash_weight + rounding, 0.0),
        tolerance=tolerance,
    )
    if result is None:
        raise ValueError("fractions leave non-positive wealth in an outcome")
    if not result:
        raise ValueError("fractions do not satisfy the joint Kelly KKT conditions")


def _kkt_holds_for_some_cash(
    probabilities: FloatArray,
    payouts: FloatArray,
    bet_weights: FloatArray,
    *,
    low: float,
    high: float,
    tolerance: float,
) -> bool | None:
    """Return whether KKT holds for some cash in [low, high], or None without positive wealth.

    With the bets fixed, every gradient decreases as cash grows. The upper
    conditions (g <= 1 + tolerance) therefore hold on an interval [a, high], and the
    lower conditions of active assets are easiest to meet at its smallest point a.
    """

    def gradients_at(cash: float) -> FloatArray | None:
        weights = np.concatenate((np.asarray([cash]), bet_weights))
        if not _has_positive_wealth(payouts, weights):
            return None
        return _asset_gradients(probabilities, payouts, weights)

    def upper_conditions_hold(gradients: FloatArray | None) -> bool:
        return gradients is not None and bool(np.all(gradients - 1.0 <= tolerance))

    high_gradients = gradients_at(high)
    if high_gradients is None:
        return None
    if not upper_conditions_hold(high_gradients):
        return False
    point = low
    gradients = gradients_at(low)
    if not upper_conditions_hold(gradients):
        lower, upper = low, high
        for _ in range(_CASH_BISECTION_STEPS):
            middle = (lower + upper) / 2.0
            if middle in (lower, upper):
                break
            if upper_conditions_hold(gradients_at(middle)):
                upper = middle
            else:
                lower = middle
        point = upper
        gradients = gradients_at(upper)
    weights = np.concatenate((np.asarray([point]), bet_weights))
    return _kkt_satisfied(probabilities, payouts, weights, tolerance, gradients=gradients)


def _refine_joint_kelly(
    probabilities: FloatArray,
    payouts: FloatArray,
    weights: FloatArray,
    *,
    tolerance: float,
    max_iterations: int,
) -> FloatArray | None:
    # Refinement does not prune: a weight reaches exactly 0 only when a step hits
    # its bound, so optimal weights below _MIN_WEIGHT stay reachable.
    for _ in range(max_iterations):
        gradients = _asset_gradients(probabilities, payouts, weights)
        if _kkt_satisfied(probabilities, payouts, weights, tolerance, gradients=gradients):
            return weights

        active = weights > 0.0
        directions: list[FloatArray] = []
        if bool(np.all(np.abs(gradients[active] - 1.0) <= tolerance)):
            inactive_violations = np.flatnonzero((~active) & (gradients > 1.0 + tolerance))
            directions.append(
                _toward_asset(
                    weights, int(inactive_violations[np.argmax(gradients[inactive_violations])])
                )
            )
        else:
            directions.append(_newton_direction(probabilities, payouts, weights, gradients, active))
        transfer = _transfer_direction(weights, gradients)
        if transfer is not None:
            directions.append(transfer)
        directions.append(_toward_best_asset(weights, gradients))

        candidate = None
        for direction in directions:
            candidate = _line_search(probabilities, payouts, weights, direction, gradients)
            if candidate is not None:
                break
        if candidate is None:
            return None
        weights = candidate

    gradients = _asset_gradients(probabilities, payouts, weights)
    if _kkt_satisfied(probabilities, payouts, weights, tolerance, gradients=gradients):
        return weights
    return None


def _newton_direction(
    probabilities: FloatArray,
    payouts: FloatArray,
    weights: FloatArray,
    gradients: FloatArray,
    active: npt.NDArray[np.bool_],
) -> FloatArray:
    # Work in reduced coordinates d = Z y on the simplex: each free active asset i
    # moves against the largest active weight r (column e_i - e_r), so sum(d) = 0
    # holds by construction. Symmetric diagonal scaling keeps a tiny required
    # weight (huge curvature) from swamping the other directions in the solve.
    active_indices = np.flatnonzero(active)
    direction = np.zeros_like(weights)
    if len(active_indices) < 2:
        return direction
    reference = int(active_indices[np.argmax(weights[active_indices])])
    free_indices = active_indices[active_indices != reference]
    wealth = payouts @ weights
    relative_payouts = payouts[:, free_indices] - payouts[:, [reference]]
    curvature = (relative_payouts.T * (probabilities / np.square(wealth))) @ relative_payouts
    reduced_gradient = gradients[free_indices] - gradients[reference]
    diagonal = np.diag(curvature)
    scale = np.ones_like(diagonal)
    positive_diagonal = diagonal > 0.0
    scale[positive_diagonal] = 1.0 / np.sqrt(diagonal[positive_diagonal])
    scaled_curvature = curvature * scale[:, None] * scale[None, :]
    scaled_step, *_ = np.linalg.lstsq(
        scaled_curvature, scale * reduced_gradient, rcond=_LSTSQ_RCOND
    )
    reduced_step = scale * scaled_step
    direction[free_indices] = reduced_step
    direction[reference] = -float(np.sum(reduced_step))
    return direction


def _transfer_direction(weights: FloatArray, gradients: FloatArray) -> FloatArray | None:
    """Move weight from the active asset with the lowest gradient to the highest-gradient asset.

    It is an ascent direction (g_j - g_k > 0) that does not depend on the
    curvature, so it still moves when nearly proportional payouts leave the
    Newton system with a near-null direction.
    """
    active_indices = np.flatnonzero(weights > 0.0)
    source = int(active_indices[np.argmin(gradients[active_indices])])
    target = int(np.argmax(gradients))
    if target == source or gradients[target] <= gradients[source]:
        return None
    direction = np.zeros_like(weights)
    direction[target] = 1.0
    direction[source] = -1.0
    return direction


def _toward_best_asset(weights: FloatArray, gradients: FloatArray) -> FloatArray:
    return _toward_asset(weights, int(np.argmax(gradients)))


def _toward_asset(weights: FloatArray, asset_index: int) -> FloatArray:
    direction = -weights.copy()
    direction[asset_index] += 1.0
    return direction


def _line_search(
    probabilities: FloatArray,
    payouts: FloatArray,
    weights: FloatArray,
    direction: FloatArray,
    gradients: FloatArray,
) -> FloatArray | None:
    directional_derivative = float(np.dot(gradients, direction))
    if directional_derivative <= 0.0 or not isfinite(directional_derivative):
        return None

    decreasing_indices = np.flatnonzero(direction < 0.0)
    blocking_indices = np.empty(0, dtype=np.intp)
    maximum_step = 1.0
    if len(decreasing_indices) > 0:
        ratios = -weights[decreasing_indices] / direction[decreasing_indices]
        maximum_step = float(np.min(ratios))
        # Every weight whose bound ties the minimum within rounding reaches 0
        # together; a weight left at a rounding residue would take extra
        # refinement steps to remove.
        tie_limit = maximum_step * (1.0 + _STEP_BOUND_TIE_FACTOR * _FLOAT_EPSILON)
        blocking_indices = decreasing_indices[ratios <= tie_limit]
    # The step to the bound is always tried once, even below _MIN_STEP, so a
    # rounding residue of a weight can still be moved to exactly 0.
    step = min(1.0, maximum_step)
    if step <= 0.0:
        return None

    current_growth = _log_growth(probabilities, payouts, weights)
    current_residual = _kkt_residual(gradients, weights)
    resolution = _growth_resolution(current_growth)
    while step == maximum_step or step >= _MIN_STEP:
        candidate_weights = weights + step * direction
        candidate_weights[candidate_weights < 0.0] = 0.0
        if step >= maximum_step:
            candidate_weights[blocking_indices] = 0.0
        candidate = _normalise_portfolio_weights(candidate_weights)
        if np.array_equal(candidate, weights) or not _has_positive_wealth(payouts, candidate):
            step /= 2.0
            continue
        gain = _log_growth(probabilities, payouts, candidate) - current_growth
        # A gain above the float resolution of G is accepted when it meets
        # Armijo. Any gain not below minus the resolution is also accepted when
        # the KKT residual strictly drops, or when the step only removes assets
        # whose gradient stays below 1 before and after. Such a step strictly
        # shrinks the active set, but later steps may add an asset back, so
        # max_refinement_iterations bounds refinement. The residual alone misses
        # that progress when two removable residues share the largest gap.
        if gain > resolution and gain >= _ARMIJO_COEFFICIENT * step * directional_derivative:
            return candidate
        if gain >= -resolution:
            candidate_gradients = _asset_gradients(probabilities, payouts, candidate)
            if _kkt_residual(candidate_gradients, candidate) < current_residual:
                return candidate
            if _only_removes_assets_below_unit_gradient(
                weights, candidate, gradients, candidate_gradients
            ):
                return candidate
        step /= 2.0
    return None


def _only_removes_assets_below_unit_gradient(
    weights: FloatArray,
    candidate: FloatArray,
    gradients: FloatArray,
    candidate_gradients: FloatArray,
) -> bool:
    active = weights > 0.0
    candidate_active = candidate > 0.0
    removed = active & ~candidate_active
    return bool(
        np.any(removed)
        and not np.any(candidate_active & ~active)
        and np.all(gradients[removed] < 1.0)
        and np.all(candidate_gradients[removed] < 1.0)
    )


def _normalise_with_safe_pruning(
    probabilities: FloatArray, payouts: FloatArray, weights: FloatArray
) -> FloatArray:
    del probabilities
    normalised = _normalise_portfolio_weights(weights)
    subthreshold = np.flatnonzero(normalised < _MIN_WEIGHT)
    for asset_index in subthreshold[np.argsort(normalised[subthreshold], kind="stable")]:
        if normalised[asset_index] >= _MIN_WEIGHT:
            continue
        pruned = _without_asset_if_safe(payouts, normalised, int(asset_index))
        if pruned is not None:
            normalised = pruned
    return normalised


def _normalise_portfolio_weights(weights: FloatArray) -> FloatArray:
    total = float(np.sum(weights))
    if total <= 0.0 or not isfinite(total):
        raise RuntimeError("joint Kelly solver produced invalid portfolio weights")
    return weights / total


def _without_asset_if_safe(
    payouts: FloatArray, weights: FloatArray, asset_index: int
) -> FloatArray | None:
    candidate = weights.copy()
    candidate[asset_index] = 0.0
    try:
        candidate = _normalise_portfolio_weights(candidate)
    except RuntimeError:
        return None
    return candidate if _has_positive_wealth(payouts, candidate) else None


def _has_positive_wealth(payouts: FloatArray, weights: FloatArray) -> bool:
    wealth = payouts @ weights
    return bool(np.all(np.isfinite(wealth)) and np.all(wealth > 0.0))


def _log_growth(probabilities: FloatArray, payouts: FloatArray, weights: FloatArray) -> float:
    wealth = payouts @ weights
    if np.any(wealth <= 0.0) or not np.all(np.isfinite(wealth)):
        return float("-inf")
    return float(np.sum(probabilities * np.log(wealth)))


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
    probabilities /= float(np.sum(probabilities))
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


def _kkt_residual(gradients: FloatArray, weights: FloatArray) -> float:
    active = weights > 0.0
    active_residual = float(np.max(np.abs(gradients[active] - 1.0)))
    inactive_residual = float(np.max(np.maximum(gradients[~active] - 1.0, 0.0), initial=0.0))
    return max(active_residual, inactive_residual)


def _growth_resolution(growth: float) -> float:
    return _GROWTH_RESOLUTION_FACTOR * _FLOAT_EPSILON * max(1.0, abs(growth))


def _validated_bet_fractions(bet_fractions: npt.ArrayLike, count: int) -> FloatArray:
    try:
        fractions = np.asarray(bet_fractions, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError("bet_fractions must be a numeric array") from exc
    if fractions.ndim != 1 or len(fractions) != count:
        raise ValueError("bet_fractions must have one fraction for each bet")
    if not np.all(np.isfinite(fractions)) or np.any(fractions < 0.0):
        raise ValueError("bet_fractions must be finite and non-negative")
    if fsum(float(fraction) for fraction in fractions) > 1.0 + (count + 1) * _FLOAT_EPSILON:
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


def _validate_max_refinement_iterations(value: int) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= _MAX_REFINEMENT_ITERATIONS
    ):
        raise ValueError(
            f"max_refinement_iterations must be between 0 and {_MAX_REFINEMENT_ITERATIONS}"
        )


__all__ = [
    "RaceOutcomeDistribution",
    "check_joint_kelly_kkt",
    "outcome_payout_multipliers",
    "outcome_probability",
    "solve_joint_kelly",
    "solve_outcome_kelly",
]
