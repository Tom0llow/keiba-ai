"""Tests for the sequential rating against an independent scalar calculation."""

import numpy as np
import pytest

from make_features.asof_history.contract import RatingSpec
from make_features.asof_history.ratings import RatingKeys, RatingValues, rate

SPEC = RatingSpec("test", "perf", "flat", 0.5, 0.6, 0.01, 0.02, 0.03, 0.05, "test")


def _rate(
    days: list[int],
    horses: list[list[int]],
    scores: list[list[float]],
    *,
    trainers: list[list[int]] | None = None,
    sires: list[list[int]] | None = None,
    card_jockeys: list[list[int]] | None = None,
) -> RatingValues:
    sizes = [len(race) for race in horses]
    jockeys = [
        [10 * index + 1 + place for place in range(len(race))] for index, race in enumerate(horses)
    ]
    flat = np.concatenate
    return rate(
        RatingKeys(
            race_start=np.cumsum([0, *sizes[:-1]]),
            day=np.repeat(days, sizes),
            horse=flat([np.array(race) for race in horses]),
            jockey=flat([np.array(race) for race in jockeys]),
            card_jockey=flat([np.array(race) for race in card_jockeys or jockeys]),
            trainer=flat([np.array(race) for race in trainers or horses]),
            sire=flat([np.array(race) for race in sires or horses]),
        ),
        SPEC,
        flat([np.array(race, dtype=np.float64) for race in scores]),
        np.ones(sum(sizes), dtype=np.bool_),
    )


def test_first_update_matches_a_scalar_calculation_with_shared_trainer_and_sire() -> None:
    # Horses 0 and 1 share trainer 0 and sire 0; horse 2 has its own.
    result = _rate(
        [100, 108],
        [[0, 1, 2], [0, 1, 2, 3]],
        [[1.0, 0.0, -2.0], [0.0, 0.0, 0.0, 0.0]],
        trainers=[[0, 0, 1], [0, 0, 1, 0]],
        sires=[[0, 0, 1], [0, 0, 1, 0]],
    )
    scores = [1.0, 0.0, -2.0]
    centre = sum(scores) / 3  # equal variances give equal weights
    errors = [score - centre for score in scores]
    weight = 1 / (0.6 + 0.02 + 0.03 + 0.5)
    mean = [0.6 * weight * error for error in errors]
    variance = 0.6 * (1 - 0.6 * weight) + 0.01 * 8
    trainer = [0.03 * weight * (errors[0] + errors[1]), 0.03 * weight * errors[2]]
    sire = 0.05 * weight * (errors[0] + errors[1])

    np.testing.assert_allclose(result.mean[3:], [*mean, sire])
    np.testing.assert_allclose(result.variance[3:], [variance] * 3 + [0.6])
    np.testing.assert_allclose(result.trainer[3:], [trainer[0], trainer[0], trainer[1], trainer[0]])
    np.testing.assert_array_equal(result.mean[:3], [0, 0, 0])


def test_a_result_is_seen_after_eight_days_and_not_after_seven() -> None:
    seen = _rate([100, 108], [[0, 1, 2]] * 2, [[1, 0, -1], [0, 0, 0]])
    unseen = _rate([100, 107], [[0, 1, 2]] * 2, [[1, 0, -1], [0, 0, 0]])

    assert seen.mean[3] > 0
    np.testing.assert_array_equal(unseen.mean[3:], [0, 0, 0])


def test_races_with_fewer_than_three_scores_teach_nothing() -> None:
    result = _rate([100, 120], [[0, 1, 2]] * 2, [[1.0, np.nan, -1.0], [0, 0, 0]])
    np.testing.assert_array_equal(result.mean, np.zeros(6))
    np.testing.assert_array_equal(result.variance, np.full(6, 0.6))


def test_the_prediction_uses_the_card_jockey() -> None:
    jockeys = [[1, 2, 3], [2, 2, 3]]
    result = _rate(
        [100, 120], [[0, 1, 2], [3, 4, 5]], [[1.0, 0.0, -1.0], [0, 0, 0]], card_jockeys=jockeys
    )
    assert result.jockey[3] == result.jockey[4] == pytest.approx(0)
    assert result.jockey[5] < 0


def test_a_rated_horse_returns_to_the_prior_variance_after_a_long_break() -> None:
    result = _rate([100, 1000], [[0, 1, 2]] * 2, [[1, 0, -1], [0, 0, 0]])
    np.testing.assert_array_equal(result.variance[3:], [0.6] * 3)
    assert result.mean[3] > 0
