"""Compose and structurally validate the stage models' prediction and evaluation settings."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import cast

from hydra import compose, initialize_config_dir
from omegaconf import OmegaConf

from configuration.value_checks import (
    require_bootstrap,
    require_consecutive_years,
    require_integer,
    require_pinned_path,
    require_probability_bands,
    require_year,
)

TREE_NAMES = ("winner", "final_win_odds", "second", "third")
_YEARS = ("winner_train_start_year", "winner_first_year", "stage_first_year", "last_year")
_PREDICT_KEYS = {
    "datamart_path",
    "datamart_manifest_sha256",
    "delayed_datamart_path",
    "delayed_datamart_manifest_sha256",
    "delayed_quote_cutoff_minutes",
    *_YEARS,
    *TREE_NAMES,
}
_TREE_KEYS = {"lightgbm", "num_boost_round", "early_stopping_rounds"}
REGRESSION_PARAMETERS = {
    "learning_rate",
    "num_leaves",
    "min_data_in_leaf",
    "feature_fraction",
    "bagging_fraction",
    "bagging_freq",
    "num_threads",
    "seed",
    "deterministic",
    "force_col_wise",
}
_CHOICE_PARAMETERS = REGRESSION_PARAMETERS | {"lambda_l2"}
_EVALUATE_KEYS = {
    "predictions_path",
    "predictions_manifest_sha256",
    "datamart_path",
    "datamart_manifest_sha256",
    "score_years",
    "bootstrap",
    "win_probability_bands",
    "ticket_probability_bands",
}


_FINAL_INPUTS = ("datamart", "stage_predictions", "combination_odds", "rule_values")
_FINAL_KEYS = {
    *(f"{name}_{part}" for name in _FINAL_INPUTS for part in ("path", "manifest_sha256")),
    "purchase_year",
}


def load_final_training_config(
    config_dir: Path, *, config_name: str = "final", overrides: Sequence[str] = ()
) -> dict[str, object]:
    """Return the resolved settings of the final training: its pinned inputs and the year."""
    values = _compose(config_dir, config_name, overrides, _FINAL_KEYS)
    for name in _FINAL_INPUTS:
        require_pinned_path(values, name)
    require_year(values["purchase_year"], "purchase_year")
    return values


def load_stage_prediction_config(
    config_dir: Path, *, config_name: str = "predict", overrides: Sequence[str] = ()
) -> dict[str, object]:
    """Return the resolved yearly prediction config with exact keys and valid types.

    Every tree must name exactly the parameters of its definition, because LightGBM ignores
    a misspelled one. Year relations are checked by the models that use them.
    """
    values = _compose(config_dir, config_name, overrides, _PREDICT_KEYS)
    require_pinned_path(values, "datamart")
    delayed = ("delayed_datamart_path", "delayed_datamart_manifest_sha256")
    if any(values[name] is not None for name in delayed):
        require_pinned_path(values, "delayed_datamart")
    require_integer(values["delayed_quote_cutoff_minutes"], "delayed_quote_cutoff_minutes")
    for name in _YEARS:
        require_year(values[name], name)
    for name in TREE_NAMES:
        tree = values[name]
        if not isinstance(tree, dict) or set(tree) != _TREE_KEYS:
            raise ValueError(f"{name} must contain lightgbm and the two boosting lengths")
        parameters = tree["lightgbm"]
        expected = REGRESSION_PARAMETERS if name == "final_win_odds" else _CHOICE_PARAMETERS
        if not isinstance(parameters, dict) or set(parameters) != expected:
            raise ValueError(f"{name}.lightgbm must name exactly {', '.join(sorted(expected))}")
        for key in ("num_boost_round", "early_stopping_rounds"):
            if require_integer(tree[key], f"{name}.{key}") < 1:
                raise ValueError(f"{name}.{key} must be a positive integer")
    return values


def load_stage_evaluation_config(
    config_dir: Path, *, config_name: str = "develop", overrides: Sequence[str] = ()
) -> dict[str, object]:
    """Return the resolved evaluation config with exact keys, valid types and ordered bands."""
    values = _compose(config_dir, config_name, overrides, _EVALUATE_KEYS)
    require_pinned_path(values, "predictions")
    require_pinned_path(values, "datamart")
    require_consecutive_years(values["score_years"], "score_years")
    require_bootstrap(values["bootstrap"])
    for name in ("win_probability_bands", "ticket_probability_bands"):
        require_probability_bands(values[name], name)
    return values


def _compose(
    config_dir: Path, config_name: str, overrides: Sequence[str], keys: set[str]
) -> dict[str, object]:
    with initialize_config_dir(version_base="1.3", config_dir=str(config_dir.resolve())):
        config = compose(config_name=config_name, overrides=list(overrides))
        raw = OmegaConf.to_container(config, resolve=True, throw_on_missing=True)
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError("stage model config has missing or unsupported keys")
    return cast(dict[str, object], raw)
