"""Compose and structurally validate the stage models' prediction and evaluation settings."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from itertools import pairwise
from pathlib import Path
from typing import cast

from hydra import compose, initialize_config_dir
from omegaconf import OmegaConf

from configuration.value_checks import require_integer, require_numbers, require_year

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
_REGRESSION_PARAMETERS = {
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
_CHOICE_PARAMETERS = _REGRESSION_PARAMETERS | {"lambda_l2"}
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
_BOOTSTRAP_KEYS = {"resamples", "seed", "confidence"}


def load_stage_prediction_config(
    config_dir: Path, *, config_name: str = "predict", overrides: Sequence[str] = ()
) -> dict[str, object]:
    """Return the resolved yearly prediction config with exact keys and valid types.

    Every tree must name exactly the parameters of its definition, because LightGBM ignores
    a misspelled one. Year relations are checked by the models that use them.
    """
    values = _compose(config_dir, config_name, overrides, _PREDICT_KEYS)
    _require_pinned_path(values, "datamart_path", "datamart_manifest_sha256")
    delayed = ("delayed_datamart_path", "delayed_datamart_manifest_sha256")
    if any(values[name] is not None for name in delayed):
        _require_pinned_path(values, *delayed)
    require_integer(values["delayed_quote_cutoff_minutes"], "delayed_quote_cutoff_minutes")
    for name in _YEARS:
        require_year(values[name], name)
    for name in TREE_NAMES:
        tree = values[name]
        if not isinstance(tree, dict) or set(tree) != _TREE_KEYS:
            raise ValueError(f"{name} must contain lightgbm and the two boosting lengths")
        parameters = tree["lightgbm"]
        expected = _REGRESSION_PARAMETERS if name == "final_win_odds" else _CHOICE_PARAMETERS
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
    _require_pinned_path(values, "predictions_path", "predictions_manifest_sha256")
    _require_pinned_path(values, "datamart_path", "datamart_manifest_sha256")
    years = values["score_years"]
    if not isinstance(years, list) or not years:
        raise ValueError("score_years must be a nonempty list")
    for year in years:
        require_year(year, "score_years")
    if any(right != left + 1 for left, right in pairwise(years)):
        raise ValueError("score_years must be consecutive")
    bootstrap = values["bootstrap"]
    if not isinstance(bootstrap, dict) or set(bootstrap) != _BOOTSTRAP_KEYS:
        raise ValueError("bootstrap must contain resamples, seed and confidence")
    if require_integer(bootstrap["resamples"], "bootstrap.resamples") < 1:
        raise ValueError("bootstrap.resamples must be a positive integer")
    if require_integer(bootstrap["seed"], "bootstrap.seed") < 0:
        raise ValueError("bootstrap.seed must be a non-negative integer")
    (confidence,) = require_numbers([bootstrap["confidence"]], "bootstrap.confidence")
    if not 0.0 < confidence < 1.0:
        raise ValueError("bootstrap.confidence must be between zero and one")
    for name in ("win_probability_bands", "ticket_probability_bands"):
        bands = require_numbers(values[name], name)
        if len(bands) < 2 or bands[0] != 0.0 or bands[-1] != 1.0:
            raise ValueError(f"{name} must start at zero and end at one")
        if any(left >= right for left, right in pairwise(bands)):
            raise ValueError(f"{name} must be strictly increasing")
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


def _require_pinned_path(values: Mapping[str, object], path: str, digest: str) -> None:
    if not isinstance(values[path], str) or not values[path]:
        raise ValueError(f"{path} must be a nonempty string")
    sha256 = values[digest]
    if not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
        raise ValueError(f"{digest} must be a lowercase SHA-256 hex digest")
