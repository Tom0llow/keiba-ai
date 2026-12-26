"""Tests for softmax probabilities by race and the conditional logit fit."""

from itertools import pairwise

import numpy as np
import pytest

from models.dataset.stage_arrays import offsets_of_sizes
from models.probability.conditional_logit import (
    ConditionalLogitError,
    chosen_log_loss,
    fit_conditional_logit,
    race_log_softmax,
    race_softmax,
)
from models.probability.market_blend import BlendRace, fit_market_blend

OFFSETS = offsets_of_sizes(np.array([3, 4]))


def _races(columns: int, count: int = 400) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Draw winners from known coefficients over races of five to nine horses."""
    rng = np.random.default_rng(7)
    offsets = offsets_of_sizes(np.array([5 + index % 5 for index in range(count)]))
    features = rng.normal(size=(int(offsets[-1]), columns))
    strength = features @ np.array([0.8, -0.4, 0.3])[:columns] + rng.gumbel(size=len(features))
    best = np.repeat(np.maximum.reduceat(strength, offsets[:-1]), np.diff(offsets))
    return features, strength == best, offsets


def test_probabilities_sum_to_one_per_race_and_survive_large_scores() -> None:
    scores = np.array([1000.0, 1001.0, 999.0, -2000.0, 0.0, 0.0, -1000.0])
    probability = race_softmax(scores, OFFSETS)

    np.testing.assert_allclose(np.add.reduceat(probability, OFFSETS[:-1]), 1)
    weights = np.exp([0.0, 1.0, -1.0])
    np.testing.assert_allclose(probability[:3], weights / weights.sum())
    np.testing.assert_allclose(probability[3:], [0, 0.5, 0.5, 0], atol=1e-300)
    log_probability = race_log_softmax(scores, OFFSETS)
    assert np.isfinite(log_probability).all()
    np.testing.assert_allclose(np.exp(log_probability), probability)


def test_the_loss_is_that_of_each_races_chosen_horse() -> None:
    log_probability = np.log([0.2, 0.3, 0.5, 0.1, 0.2, 0.3, 0.4])
    chosen = np.array([False, True, False, True, False, False, False])
    np.testing.assert_allclose(
        chosen_log_loss(log_probability, chosen, OFFSETS), -np.log([0.3, 0.1])
    )
    with pytest.raises(ValueError, match="exactly one chosen"):
        chosen_log_loss(log_probability, np.zeros(7, dtype=np.bool_), OFFSETS)


@pytest.mark.parametrize("columns", [1, 2, 3])
def test_the_fit_is_a_maximum_of_the_likelihood(columns: int) -> None:
    features, chosen, offsets = _races(columns)
    fitted = np.array(fit_conditional_logit(features, chosen, offsets))

    def loss(theta: np.ndarray) -> float:
        return float(
            chosen_log_loss(race_log_softmax(features @ theta, offsets), chosen, offsets).mean()
        )

    for column in range(columns):
        step = np.zeros(columns)
        step[column] = 1e-4
        assert (loss(fitted + step) - loss(fitted - step)) / 2e-4 == pytest.approx(0, abs=1e-7)
        assert loss(fitted + 100 * step) > loss(fitted) < loss(fitted - 100 * step)


def test_two_columns_agree_with_the_operating_market_blend() -> None:
    features, chosen, offsets = _races(2)
    races = [
        BlendRace(
            tuple(features[start:stop, 0].tolist()),
            tuple(features[start:stop, 1].tolist()),
            int(np.flatnonzero(chosen[start:stop])[0]),
        )
        for start, stop in pairwise(offsets.tolist())
    ]
    blend = fit_market_blend(races, min_races=1, tolerance=1e-10, max_iterations=100)
    assert blend.alpha is not None
    assert blend.beta is not None
    np.testing.assert_allclose(
        fit_conditional_logit(features, chosen, offsets), [blend.alpha, blend.beta], atol=1e-8
    )


def test_data_without_a_unique_maximum_fail() -> None:
    features, _, offsets = _races(1)
    best = np.repeat(np.maximum.reduceat(features[:, 0], offsets[:-1]), np.diff(offsets))
    with pytest.raises(ConditionalLogitError):
        fit_conditional_logit(features, features[:, 0] == best, offsets)
    features, chosen, offsets = _races(1)
    with pytest.raises(ConditionalLogitError, match="do not determine"):
        fit_conditional_logit(np.repeat(features, 2, axis=1), chosen, offsets)
    features[3] = np.nan
    with pytest.raises(ValueError, match="must be finite"):
        fit_conditional_logit(features, chosen, offsets)
