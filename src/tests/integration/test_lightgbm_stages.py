"""Tests for the stage boosters against leaf values calculated by hand."""

import numpy as np
import pytest

from models.backends.lightgbm_stages import (
    ChoiceRows,
    TreeSettings,
    fit_choice_booster,
    fit_regression_booster,
)
from models.dataset.stage_arrays import offsets_of_sizes

pytestmark = pytest.mark.integration
RACES, SIZE = 200, 6
OFFSETS = offsets_of_sizes(np.full(RACES, SIZE))
STUMP = {
    "learning_rate": 1.0,
    "num_leaves": 2,
    "min_data_in_leaf": 1,
    "min_sum_hessian_in_leaf": 0.0,
    "num_threads": 1,
    "seed": 0,
    "deterministic": True,
    "force_col_wise": True,
}


def _choices(base_weight: float, seed: int = 0) -> tuple[ChoiceRows, np.ndarray]:
    """Return races won by the horse with the best noisy flag, and that flag."""
    rng = np.random.default_rng(seed)
    flag = (rng.random(RACES * SIZE) < 0.5).astype(np.float64)
    strength = (flag + rng.gumbel(size=len(flag))).reshape(RACES, SIZE)
    chosen = (strength == strength.max(axis=1, keepdims=True)).reshape(-1)
    base = base_weight * flag + 0.3 * rng.normal(size=len(flag))
    return ChoiceRows(flag[:, None].astype(np.float32), base, chosen, OFFSETS), flag


def test_the_first_tree_follows_from_the_base_scores() -> None:
    train, flag = _choices(1.5)
    booster = fit_choice_booster(train, train, TreeSettings(STUMP, 1, 1))

    strength = np.exp(train.base_scores).reshape(RACES, SIZE)
    probability = (strength / strength.sum(axis=1, keepdims=True)).reshape(-1)
    gradient = probability - train.chosen
    hessian = probability * (1 - probability)
    leaf = {
        value: -gradient[flag == value].sum() / hessian[flag == value].sum() for value in (0.0, 1.0)
    }
    assert booster.iterations == 1
    np.testing.assert_allclose(
        booster.predict(train.features), np.where(flag == 1, leaf[1.0], leaf[0.0]), rtol=1e-5
    )


def test_near_certain_horses_keep_a_minimum_curvature() -> None:
    # One horse per race is almost certain, and it loses every tenth race.
    flag = np.zeros((RACES, SIZE))
    flag[:, 0] = 1
    chosen = np.zeros((RACES, SIZE), dtype=np.bool_)
    lost = np.arange(RACES) % 10 == 0
    chosen[~lost, 0] = True
    chosen[lost, 1] = True
    rows = ChoiceRows(
        flag.reshape(-1, 1).astype(np.float32), 30 * flag.reshape(-1), chosen.reshape(-1), OFFSETS
    )
    booster = fit_choice_booster(rows, rows, TreeSettings(STUMP, 1, 1))
    # Its own curvature p(1 - p) is about 1e-13; the floor of 1e-6 replaces it.
    expected = -np.count_nonzero(lost) / (RACES * 1e-6)
    np.testing.assert_allclose(booster.predict(rows.features)[0], expected, rtol=1e-4)


def test_early_stopping_starts_from_the_validation_base_scores() -> None:
    train, _ = _choices(0.0)
    settings = TreeSettings({**STUMP, "learning_rate": 0.05}, 60, 5)
    fair, _ = _choices(0.0, seed=1)
    # These scores already trust the flag far too much, so every further tree is worse.
    overconfident, _ = _choices(5.0, seed=1)
    assert fit_choice_booster(train, fair, settings).iterations > 10
    assert fit_choice_booster(train, overconfident, settings).iterations == 1


def test_the_regression_predicts_the_mean_of_each_leaf() -> None:
    rng = np.random.default_rng(2)
    flag = (rng.random(500) < 0.5).astype(np.float32)[:, None]
    target = 0.4 * flag[:, 0] - 0.1 + rng.normal(0, 0.05, 500)
    booster = fit_regression_booster(flag, target, flag, target, TreeSettings(STUMP, 1, 1))
    for value in (0.0, 1.0):
        rows = flag[:, 0] == value
        np.testing.assert_allclose(booster.predict(flag)[rows], target[rows].mean(), rtol=1e-4)


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        (({"objective": "binary"}, 1, 1), "reserved keys"),
        (({}, 0, 1), "num_boost_round must be a positive integer"),
        (({}, 1, True), "early_stopping_rounds must be a positive integer"),
    ],
)
def test_invalid_settings_are_rejected(
    settings: tuple[dict[str, object], int, int], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        TreeSettings(*settings)


def test_a_weighted_regression_fits_the_weighted_mean_of_each_leaf() -> None:
    flag = np.repeat([0.0, 1.0], 100)
    features = flag[:, None].astype(np.float32)
    target = flag + np.tile([0.0, 1.0], 100)
    weights = np.tile([3.0, 1.0], 100)
    settings = TreeSettings(STUMP, 1, 1)
    plain = fit_regression_booster(features, target, features, target, settings)
    weighted = fit_regression_booster(
        features, target, features, target, settings, train_weights=weights
    )
    np.testing.assert_allclose(plain.predict(features), flag + 0.5, rtol=1e-6)
    np.testing.assert_allclose(weighted.predict(features), flag + 0.25, rtol=1e-6)


def test_validation_weights_decide_when_to_stop() -> None:
    rng = np.random.default_rng(0)
    features = rng.normal(size=(400, 1)).astype(np.float32)
    # The validation rows on the left agree with the training rows, those on the right do not.
    target = np.where(features[:, 0] > 0, 1.0, -1.0)
    valid_target = np.full(400, -1.0)
    settings = TreeSettings({**STUMP, "learning_rate": 0.1}, 50, 3)
    stops = [
        fit_regression_booster(
            features, target, features, valid_target, settings, valid_weights=weights
        ).iterations
        for weights in (
            np.where(features[:, 0] > 0, 1e-3, 1.0),
            np.where(features[:, 0] > 0, 1.0, 1e-3),
        )
    ]
    assert stops[0] > stops[1] == 1
