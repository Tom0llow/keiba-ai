"""Compose and structurally validate the settings of the betting rule commands."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import cast

from hydra import compose, initialize_config_dir
from omegaconf import OmegaConf

from configuration.value_checks import (
    require_bootstrap,
    require_integer,
    require_numbers,
    require_pinned_path,
    require_year,
)

_INPUTS = ("datamart", "stage_predictions", "combination_odds")
_FIT_KEYS = {
    *(f"{name}_{part}" for name in _INPUTS for part in ("path", "manifest_sha256")),
    "purchase_year",
    "first_freeze_at",
    "first_fit_year",
    "scale_years",
}
_CHECK_KEYS = {
    "purchase_year",
    "seeds",
    "runs",
    "minimum_recovery",
    "minimum_passing_seeds",
    "bootstrap",
}
_RUN_KEYS = {"values_path", "values_manifest_sha256"}


def load_rule_fit_config(
    config_dir: Path, *, config_name: str = "fit", overrides: Sequence[str] = ()
) -> dict[str, object]:
    """Return the resolved settings of one value fit with exact keys and valid types."""
    values = _compose(config_dir, config_name, overrides, _FIT_KEYS)
    for name in _INPUTS:
        require_pinned_path(values, name)
    for name in ("purchase_year", "first_fit_year"):
        require_year(values[name], name)
    if require_integer(values["scale_years"], "scale_years") < 1:
        raise ValueError("scale_years must be a positive integer")
    if values["first_freeze_at"] is not None:
        require_clock(values["first_freeze_at"], "first_freeze_at")
    return values


def load_rule_check_config(
    config_dir: Path, *, config_name: str = "confirm", overrides: Sequence[str] = ()
) -> dict[str, object]:
    """Return the resolved settings of the yearly check with exact keys and valid types."""
    values = _compose(config_dir, config_name, overrides, _CHECK_KEYS)
    require_year(values["purchase_year"], "purchase_year")
    seeds, runs = values["seeds"], values["runs"]
    if not isinstance(seeds, list) or not seeds:
        raise ValueError("seeds must be a nonempty list")
    if len({require_integer(seed, "seeds") for seed in seeds}) != len(seeds):
        raise ValueError("seeds must be different")
    if not isinstance(runs, list) or len(runs) != len(seeds):
        raise ValueError("runs must hold one entry per seed")
    for run in runs:
        if not isinstance(run, dict) or set(run) != _RUN_KEYS:
            raise ValueError("every run must name values_path and values_manifest_sha256")
        require_pinned_path(run, "values")
    (recovery,) = require_numbers([values["minimum_recovery"]], "minimum_recovery")
    if recovery <= 0:
        raise ValueError("minimum_recovery must be positive")
    if (
        not 1
        <= require_integer(values["minimum_passing_seeds"], "minimum_passing_seeds")
        <= len(seeds)
    ):
        raise ValueError("minimum_passing_seeds must lie between one and the number of seeds")
    require_bootstrap(values["bootstrap"])
    return values


def require_clock(value: object, name: str) -> datetime:
    """Return an ISO 8601 time that names its offset, so that no time zone is guessed."""
    try:
        clock = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        clock = None
    if clock is None or clock.utcoffset() is None:
        raise ValueError(f"{name} must be an ISO 8601 time with an offset")
    return clock


def _compose(
    config_dir: Path, config_name: str, overrides: Sequence[str], keys: set[str]
) -> dict[str, object]:
    with initialize_config_dir(version_base="1.3", config_dir=str(config_dir.resolve())):
        config = compose(config_name=config_name, overrides=list(overrides))
        raw = OmegaConf.to_container(config, resolve=True, throw_on_missing=True)
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError("betting rule config has missing or unsupported keys")
    return cast(dict[str, object], raw)
