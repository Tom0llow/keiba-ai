"""Train the stage models' LightGBM boosters: one chosen horse per race, or a regression.

A choice booster learns the deviation from a given offset, such as the market. The reported
result is the number of iterations only: a validation loss would score the years that
early stopping uses (ADR-062).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, cast

import numpy as np

from models.backends.lightgbm import (
    load_lightgbm,
    split_missing_types,
    validate_pl_parameters,
)
from models.dataset.stage_arrays import BoolArray, Float32Array, FloatArray, IntArray
from models.probability.conditional_logit import race_softmax

_HESSIAN_FLOOR = 1e-6
_PROBABILITY_FLOOR = 1e-12


class NativeStageBooster(Protocol):
    """Describe the native booster operations of the stage models."""

    @property
    def best_iteration(self) -> int:
        """Return the early-stopped number of iterations."""

    def predict(self, data: object, *, num_iteration: int | None = None) -> object:
        """Return raw scores without the training offset."""


class SavedStageBooster(NativeStageBooster, Protocol):
    """Describe the further native operations that saving and loading need."""

    def model_to_string(self, num_iteration: int | None = None) -> str:
        """Return the LightGBM text of the leading iterations."""

    def num_feature(self) -> int:
        """Return the number of columns the trees read."""

    def current_iteration(self) -> int:
        """Return the number of iterations the booster holds."""

    def dump_model(self, num_iteration: int | None = None) -> object:
        """Return the trees as nested dictionaries."""


@dataclass(frozen=True)
class TreeSettings:
    """Hold the LightGBM parameters and the boosting length of one booster."""

    parameters: Mapping[str, object]
    num_boost_round: int
    early_stopping_rounds: int

    def __post_init__(self) -> None:
        """Reject reserved parameters and empty training."""
        validate_pl_parameters(self.parameters)
        for name in ("num_boost_round", "early_stopping_rounds"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True)
class ChoiceRows:
    """Hold the rows of races that each have one chosen horse.

    ``base_scores`` is the score every row starts from; the booster adds to it.
    """

    features: Float32Array
    base_scores: FloatArray
    chosen: BoolArray
    offsets: IntArray


@dataclass(frozen=True)
class StageBooster:
    """Hold a trained booster and the number of iterations to use."""

    native: NativeStageBooster
    iterations: int

    def predict(self, features: Float32Array) -> FloatArray:
        """Return the finite raw score of each row, without any offset."""
        scores = np.asarray(
            self.native.predict(features, num_iteration=self.iterations), dtype=np.float64
        )
        if scores.shape != (len(features),) or not np.all(np.isfinite(scores)):
            raise ValueError("LightGBM returned invalid stage scores")
        return scores


def stage_booster_text(booster: StageBooster) -> str:
    """Return the used iterations as LightGBM text, which holds trees but no loss."""
    native = cast(SavedStageBooster, booster.native)
    return native.model_to_string(num_iteration=booster.iterations)


def booster_features(booster: StageBooster) -> int:
    """Return the number of columns a trained booster reads."""
    return cast(SavedStageBooster, booster.native).num_feature()


def columns_without_missing_branch(booster: StageBooster) -> tuple[int, ...]:
    """Return the columns on which some used split has no branch for a missing value.

    LightGBM decides this when it bins a column that has no missing value in training. A
    missing value then goes the way of zero, without an error (ADR-038).
    """
    native = cast(SavedStageBooster, booster.native)
    kinds = split_missing_types(
        native.dump_model(num_iteration=booster.iterations), native.num_feature()
    )
    return tuple(column for column, found in enumerate(kinds) if found - {"NaN"})


def load_stage_booster(text: str, *, iterations: int, features: int) -> StageBooster:
    """Read a booster back from verified text.

    Raises:
        ValueError: If the text holds another number of iterations or columns.
    """
    module = load_lightgbm()
    constructor = cast(Callable[..., object], module.__dict__["Booster"])
    native = cast(SavedStageBooster, constructor(model_str=text))
    if native.current_iteration() != iterations or native.num_feature() != features:
        raise ValueError("a stage booster differs from its manifest")
    return StageBooster(native, iterations)


def fit_choice_booster(
    train: ChoiceRows, valid: ChoiceRows, settings: TreeSettings
) -> StageBooster:
    """Maximise the softmax likelihood of the chosen rows, stopping early on ``valid``."""
    module = load_lightgbm()
    dataset = cast(Callable[..., object], module.__dict__["Dataset"])
    train_label, valid_label = (part.chosen.astype(np.float64) for part in (train, valid))
    train_set = dataset(train.features, label=train_label, init_score=train.base_scores)
    valid_set = dataset(
        valid.features, label=valid_label, init_score=valid.base_scores, reference=train_set
    )

    def objective(scores: FloatArray, _: object) -> tuple[FloatArray, FloatArray]:
        probability = race_softmax(scores, train.offsets)
        hessian = np.maximum(probability * (1 - probability), _HESSIAN_FLOOR)
        return probability - train_label, hessian

    def valid_loss(scores: FloatArray, _: object) -> tuple[str, float, bool]:
        chosen = race_softmax(scores, valid.offsets)[valid.chosen]
        return "loss", float(-np.log(np.maximum(chosen, _PROBABILITY_FLOOR)).mean()), False

    parameters = {**settings.parameters, "objective": objective, "metric": "None"}
    return _train(module.__dict__, parameters, train_set, valid_set, settings, valid_loss)


def fit_regression_booster(
    train_features: Float32Array,
    train_target: FloatArray,
    valid_features: Float32Array,
    valid_target: FloatArray,
    settings: TreeSettings,
    *,
    train_weights: FloatArray | None = None,
    valid_weights: FloatArray | None = None,
) -> StageBooster:
    """Minimise the squared error of the target, stopping early on the validation rows.

    The optional weights scale the squared error of each row in both splits.
    """
    module = load_lightgbm()
    dataset = cast(Callable[..., object], module.__dict__["Dataset"])
    train_set = dataset(train_features, label=train_target, weight=train_weights)
    valid_set = dataset(
        valid_features, label=valid_target, weight=valid_weights, reference=train_set
    )
    parameters = {**settings.parameters, "objective": "regression_l2"}
    return _train(module.__dict__, parameters, train_set, valid_set, settings, None)


def _train(
    module: Mapping[str, object],
    parameters: Mapping[str, object],
    train_set: object,
    valid_set: object,
    settings: TreeSettings,
    valid_loss: Callable[[FloatArray, object], tuple[str, float, bool]] | None,
) -> StageBooster:
    train = cast(Callable[..., object], module["train"])
    early_stopping = cast(Callable[..., object], module["early_stopping"])
    booster = cast(
        NativeStageBooster,
        train(
            {**parameters, "verbosity": -1},
            train_set,
            num_boost_round=settings.num_boost_round,
            valid_sets=[valid_set],
            feval=valid_loss,
            callbacks=[early_stopping(settings.early_stopping_rounds, verbose=False)],
        ),
    )
    iterations = booster.best_iteration
    if not 1 <= iterations <= settings.num_boost_round:
        raise ValueError("LightGBM reported an invalid best iteration")
    return StageBooster(booster, int(iterations))


__all__ = [
    "ChoiceRows",
    "NativeStageBooster",
    "StageBooster",
    "TreeSettings",
    "booster_features",
    "columns_without_missing_branch",
    "fit_choice_booster",
    "fit_regression_booster",
    "load_stage_booster",
    "stage_booster_text",
]
