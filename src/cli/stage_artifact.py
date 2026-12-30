"""Fit every model of one purchase year and publish them as one artifact (ADR-068).

The years before are not trained again: their saved out-of-sample predictions carry
everything the last year needs. No loss is printed or saved.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, cast

import typer

from cli.stage_inputs import (
    combination_odds_settings,
    pinned_path,
    print_progress,
    read_combination_outcomes,
    read_pinned_manifest,
    read_predicted_source,
    read_stage_inputs,
    run_command,
    stage_tree_settings,
)

_CONFIG_DIR = Path("configs/stage_models")
# Rows of the last year on which a booster must predict the same after it was saved.
_CHECKED_ROWS = 2_000


def model_train_stage_models(
    output_path: Annotated[Path, typer.Option("--output")],
    config_dir: Annotated[Path, typer.Option("--config-dir")] = _CONFIG_DIR,
    config_name: Annotated[str, typer.Option("--config-name")] = "final",
    overrides: Annotated[list[str] | None, typer.Option("--override")] = None,
) -> None:
    """Fit the stage models and combination odds of one purchase year and save them."""
    run_command(
        "model train-stage-models",
        lambda started: _train(output_path, config_dir, config_name, overrides or [], started),
    )


def _train(
    output_path: Path, config_dir: Path, config_name: str, overrides: list[str], started: float
) -> str:
    # Keep Hydra, NumPy, Arrow and LightGBM out of imports and CLI help.
    import numpy as np

    from configuration.stage_models import load_final_training_config
    from data.storage.directory_publisher import publish_directory, require_new_output
    from make_datamart.tables.asof import read_asof_labels
    from models.artifacts.stage_model import (
        StageModelRecord,
        boosters_of,
        read_stage_model,
        write_stage_model,
    )
    from models.backends.lightgbm_stages import booster_features
    from models.experiments.combination_odds import FEATURE_COLUMNS
    from models.experiments.provenance import experiment_provenance
    from models.experiments.stage_final_fit import fit_final_models
    from models.serialization.betting_rule import check_values_manifest, training_seed
    from models.serialization.stage_arrays import stage_labels_from_table

    require_new_output(output_path)
    config = load_final_training_config(config_dir, config_name=config_name, overrides=overrides)
    provenance = experiment_provenance()
    year = cast(int, config["purchase_year"])
    values_path, values_digest = pinned_path(config, "rule_values")
    values, rules = check_values_manifest(
        read_pinned_manifest(values_path, values_digest, "rule values")
    )
    if rules.purchase_year != year:
        raise ValueError("the rule values belong to another purchase year")
    values_config = cast(Mapping[str, object], values["config"])
    names = ("datamart", "stage_predictions", "combination_odds")
    if any(
        values_config[f"{name}_manifest_sha256"] != config[f"{name}_manifest_sha256"]
        for name in names
    ):
        raise ValueError("the rule values were fitted on other inputs")
    stage_folds_first = _first_predicted_year(config)
    predicted = read_predicted_source(config, stage_folds_first, year - 1, columns=FEATURE_COLUMNS)
    stage_config, odds_config = predicted.configs
    seed = training_seed(stage_config, odds_config)
    path, digest = pinned_path(config, "datamart")
    # The purchase year is not in the range, so its results stay closed.
    years = range(cast(int, stage_config["winner_train_start_year"]), year)
    inputs, _ = read_stage_inputs(path, digest, years)
    labels, label_horses = stage_labels_from_table(
        read_asof_labels(path, manifest_sha256=digest, years=years)
    )
    if label_horses != inputs.horse_ids:
        raise ValueError("labels do not match the feature rows")
    outcomes = read_combination_outcomes(
        path, digest, range(stage_folds_first, year), predicted.source.inputs.stage
    )
    print_progress("read", started, races=len(inputs.race_ids), rows=len(inputs.horse_ids))
    models = fit_final_models(
        inputs,
        labels,
        predicted.source,
        outcomes,
        stage_tree_settings(stage_config),
        combination_odds_settings(odds_config),
        purchase_year=year,
        first_freeze_at=rules.first_freeze_at,
    )
    trained = boosters_of(models)
    print_progress(
        "fit", started, **{f"{name}_iterations": one.iterations for name, one in trained.items()}
    )
    record = StageModelRecord(
        seed=seed,
        first_freeze_at=rules.first_freeze_at,
        inputs={
            **predicted.identities(config),
            "rule_values": {"manifest_sha256": values_digest},
        },
        config=config,
        provenance=provenance,
    )
    with publish_directory(output_path) as staging:
        manifest_sha256 = write_stage_model(
            staging, record, models, (values_path / "manifest.json").read_bytes()
        )
        # The published trees must predict what the trained ones do. Any numbers show that, so
        # one matrix is cut or repeated to the width of each booster.
        sample = inputs.features[-_CHECKED_ROWS:]
        saved = boosters_of(
            read_stage_model(staging, expected_manifest_sha256=manifest_sha256).models
        )
        for name, booster in trained.items():
            width = booster_features(booster)
            rows = np.resize(sample, (len(sample), width))
            if not np.array_equal(booster.predict(rows), saved[name].predict(rows)):
                raise ValueError(f"the saved {name} trees predict other values")
    print_progress("publish", started)
    return (
        f"Trained stage models: purchase_year={year} seed={seed} manifest_sha256={manifest_sha256}"
    )


def _first_predicted_year(config: Mapping[str, object]) -> int:
    """Return the first year with stage predictions, which starts every later window."""
    path, digest = pinned_path(config, "stage_predictions")
    manifest = cast(Mapping[str, object], read_pinned_manifest(path, digest, "stage predictions"))
    folds = cast(list[Mapping[str, object]], manifest["folds"])
    return min(cast(int, fold["purchase_year"]) for fold in folds)
