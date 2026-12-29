"""Compose and structurally validate the combination odds prediction and evaluation settings."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import cast

from hydra import compose, initialize_config_dir
from omegaconf import OmegaConf

from configuration.stage_models import REGRESSION_PARAMETERS
from configuration.value_checks import (
    require_bootstrap,
    require_consecutive_years,
    require_integer,
    require_numbers,
    require_pinned_path,
    require_probability_bands,
    require_rising,
    require_year,
)

POOL_NAMES = ("quinella", "wide", "trio")
_INPUT_KEYS = {
    f"{name}_{part}"
    for name in ("stage_predictions", "datamart", "delayed_datamart")
    for part in ("path", "manifest_sha256")
}
_WINDOWS = ("training_years", "payout_ratio_bands", "trio_blend_years")
_PREDICT_KEYS = {*_INPUT_KEYS, "last_year", *_WINDOWS, *POOL_NAMES}
_POOL_KEYS = {"lightgbm", "num_boost_round", "early_stopping_rounds", "max_rows_per_year"}
_EVALUATE_KEYS = {
    *_INPUT_KEYS,
    "predictions_path",
    "predictions_manifest_sha256",
    "score_years",
    "bootstrap",
    "odds_bands",
    "win_probability_bands",
    "ticket_probability_bands",
}


def load_combination_prediction_config(
    config_dir: Path, *, config_name: str = "predict", overrides: Sequence[str] = ()
) -> dict[str, object]:
    """Return the resolved yearly prediction config with exact keys and valid types.

    Every pool must name exactly the parameters of its definition, because LightGBM ignores a
    misspelled one.
    """
    values = _compose(config_dir, config_name, overrides, _PREDICT_KEYS)
    _require_inputs(values)
    require_year(values["last_year"], "last_year")
    for name in _WINDOWS:
        _require_positive(values[name], name)
    for name in POOL_NAMES:
        pool = values[name]
        if not isinstance(pool, dict) or set(pool) != _POOL_KEYS:
            raise ValueError(f"{name} must contain {', '.join(sorted(_POOL_KEYS))}")
        parameters = pool["lightgbm"]
        if not isinstance(parameters, dict) or set(parameters) != REGRESSION_PARAMETERS:
            expected = ", ".join(sorted(REGRESSION_PARAMETERS))
            raise ValueError(f"{name}.lightgbm must name exactly {expected}")
        for key in ("num_boost_round", "early_stopping_rounds"):
            _require_positive(pool[key], f"{name}.{key}")
        if pool["max_rows_per_year"] is not None:
            _require_positive(pool["max_rows_per_year"], f"{name}.max_rows_per_year")
    return values


def load_combination_evaluation_config(
    config_dir: Path, *, config_name: str = "develop", overrides: Sequence[str] = ()
) -> dict[str, object]:
    """Return the resolved evaluation config with exact keys, valid types and rising bands."""
    values = _compose(config_dir, config_name, overrides, _EVALUATE_KEYS)
    require_pinned_path(values, "predictions")
    _require_inputs(values)
    require_consecutive_years(values["score_years"], "score_years")
    require_bootstrap(values["bootstrap"])
    bands = require_rising(require_numbers(values["odds_bands"], "odds_bands"), "odds_bands")
    if not bands or bands[0] <= 0:
        raise ValueError("odds_bands must hold positive limits")
    for name in ("win_probability_bands", "ticket_probability_bands"):
        require_probability_bands(values[name], name)
    return values


def _require_inputs(values: dict[str, object]) -> None:
    require_pinned_path(values, "stage_predictions")
    require_pinned_path(values, "datamart")
    delayed = ("delayed_datamart_path", "delayed_datamart_manifest_sha256")
    if any(values[name] is not None for name in delayed):
        require_pinned_path(values, "delayed_datamart")


def _require_positive(value: object, name: str) -> None:
    if require_integer(value, name) < 1:
        raise ValueError(f"{name} must be a positive integer")


def _compose(
    config_dir: Path, config_name: str, overrides: Sequence[str], keys: set[str]
) -> dict[str, object]:
    with initialize_config_dir(version_base="1.3", config_dir=str(config_dir.resolve())):
        config = compose(config_name=config_name, overrides=list(overrides))
        raw = OmegaConf.to_container(config, resolve=True, throw_on_missing=True)
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError("combination odds config has missing or unsupported keys")
    return cast(dict[str, object], raw)
