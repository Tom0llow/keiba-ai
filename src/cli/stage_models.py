"""Predict the stage models year by year, and score saved predictions (ADR-062).

The two steps are separate commands on purpose. Prediction takes long and publishes no
loss; scoring opens the results of the requested years only, so that the years kept for a
single scoring stay closed until then.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, cast

import typer

from cli.stage_inputs import (
    number_tuple,
    pinned_path,
    print_progress,
    read_stage_inputs,
    read_stage_predictions,
    run_command,
)

_CONFIG_DIR = Path("configs/stage_models")
_SHARED_IDENTITY = ("snapshot_id", "rules_sha256", "fitted_sha256")


def model_predict_stages_yearly(
    output_path: Annotated[Path, typer.Option("--output")],
    config_dir: Annotated[Path, typer.Option("--config-dir")] = _CONFIG_DIR,
    config_name: Annotated[str, typer.Option("--config-name")] = "predict",
    overrides: Annotated[list[str] | None, typer.Option("--override")] = None,
) -> None:
    """Train the place models for every purchase year and save out-of-sample predictions."""
    run_command(
        "model predict-stages-yearly",
        lambda started: _predict(output_path, config_dir, config_name, overrides or [], started),
    )


def model_evaluate_stages(
    output_path: Annotated[Path, typer.Option("--output")],
    config_dir: Annotated[Path, typer.Option("--config-dir")] = _CONFIG_DIR,
    config_name: Annotated[str, typer.Option("--config-name")] = "develop",
    overrides: Annotated[list[str] | None, typer.Option("--override")] = None,
) -> None:
    """Score saved stage predictions against the market in the configured years."""
    run_command(
        "model evaluate-stages",
        lambda started: _evaluate(output_path, config_dir, config_name, overrides or [], started),
    )


def _predict(
    output_path: Path, config_dir: Path, config_name: str, overrides: list[str], started: float
) -> str:
    # Keep Hydra, NumPy, Arrow and LightGBM out of imports and CLI help.
    from configuration.stage_models import TREE_NAMES, load_stage_prediction_config
    from data.loader.file_hash import file_sha256
    from data.saver.write_json import write_json
    from data.saver.write_parquet import write_parquet
    from data.storage.directory_publisher import publish_directory, require_new_output
    from make_datamart.tables.asof import read_asof_labels
    from make_features.asof_history.contract import FREEZE_OFFSET_MINUTES
    from models.backends.lightgbm_stages import TreeSettings
    from models.experiments.provenance import experiment_provenance
    from models.experiments.stage_models import StageTreeSettings
    from models.experiments.stage_walk_forward import WalkForwardSettings, predict_yearly
    from models.serialization.stage_arrays import stage_labels_from_table
    from models.serialization.stage_predictions import (
        DELAYED_FILE,
        PREDICTIONS_FILE,
        build_manifest,
    )

    require_new_output(output_path)
    config = load_stage_prediction_config(config_dir, config_name=config_name, overrides=overrides)
    years = {
        name: cast(int, config[name])
        for name in ("winner_train_start_year", "winner_first_year", "stage_first_year")
    }
    last_year = cast(int, config["last_year"])
    trees = {}
    for name in TREE_NAMES:
        tree = cast(Mapping[str, object], config[name])
        trees[name] = TreeSettings(
            cast(Mapping[str, object], tree["lightgbm"]),
            cast(int, tree["num_boost_round"]),
            cast(int, tree["early_stopping_rounds"]),
        )
    settings = WalkForwardSettings(**years, last_year=last_year, trees=StageTreeSettings(**trees))
    # Record the code that runs, before the long read and training.
    provenance = experiment_provenance()
    path, digest = pinned_path(config, "datamart")
    first_year = settings.winner_train_start_year
    inputs, identity = read_stage_inputs(path, digest, range(first_year, last_year + 1))
    # The last purchase year needs no result; its label file stays closed.
    labels, label_horses = stage_labels_from_table(
        read_asof_labels(path, manifest_sha256=digest, years=range(first_year, last_year))
    )
    if label_horses != inputs.horse_ids[: len(label_horses)]:
        raise ValueError("labels do not match the feature rows")
    delayed = None
    identities: dict[str, object] = {
        "datamart": identity,
        "delayed_datamart": None,
    }
    if config["delayed_datamart_path"] is not None:
        path, digest = pinned_path(config, "delayed_datamart")
        cutoff = cast(int, config["delayed_quote_cutoff_minutes"])
        if cutoff <= FREEZE_OFFSET_MINUTES:
            raise ValueError("delayed_quote_cutoff_minutes must exceed the freeze offset")
        late_years = range(settings.winner_first_year, last_year + 1)
        delayed, late_identity = read_stage_inputs(
            path, digest, late_years, quote_cutoff_minutes=cutoff
        )
        # Otherwise a change of the data would look like the cost of late odds.
        if any(late_identity[name] != identity[name] for name in _SHARED_IDENTITY):
            raise ValueError("the two datamarts must share their snapshot, rules and fitted values")
        identities["delayed_datamart"] = late_identity
    print_progress("read", started, races=len(inputs.race_ids), rows=len(inputs.horse_ids))
    result = predict_yearly(
        inputs,
        labels,
        settings,
        delayed=delayed,
        progress=lambda values: print_progress("year", started, **values),
    )
    tables = {PREDICTIONS_FILE: result.predictions}
    if result.delayed is not None:
        tables[DELAYED_FILE] = result.delayed
    with publish_directory(output_path) as staging:
        files = {}
        for name, table in tables.items():
            write_parquet(table, staging / name)
            files[name] = {"sha256": file_sha256(staging / name), "rows": table.num_rows}
        manifest = build_manifest(
            inputs=identities,
            config=config,
            folds=result.folds,
            files=files,
            provenance=provenance,
        )
        write_json(staging / "manifest.json", manifest, overwrite=False)
        manifest_sha256 = file_sha256(staging / "manifest.json")
        # The published files must pass the reader that later commands use.
        read_stage_predictions(staging, manifest_sha256)
    print_progress("publish", started)
    return (
        f"Predicted stages: years={len(result.folds)} rows={result.predictions.num_rows} "
        f"manifest_sha256={manifest_sha256}"
    )


def _evaluate(
    output_path: Path, config_dir: Path, config_name: str, overrides: list[str], started: float
) -> str:
    from configuration.stage_models import load_stage_evaluation_config
    from data.loader.file_hash import file_sha256
    from data.saver.write_json import write_json
    from data.storage.directory_publisher import publish_directory, require_new_output
    from make_datamart.tables.asof import read_asof_labels
    from models.experiments.provenance import experiment_provenance
    from models.experiments.stage_evaluation import (
        FORMAT,
        FORMAT_VERSION,
        EvaluationSettings,
        evaluate_stages,
    )
    from models.serialization.stage_arrays import stage_labels_from_table

    require_new_output(output_path)
    config = load_stage_evaluation_config(config_dir, config_name=config_name, overrides=overrides)
    bootstrap = cast(Mapping[str, float], config["bootstrap"])
    settings = EvaluationSettings(
        score_years=tuple(cast(list[int], config["score_years"])),
        bootstrap_resamples=int(bootstrap["resamples"]),
        bootstrap_seed=int(bootstrap["seed"]),
        bootstrap_confidence=float(bootstrap["confidence"]),
        win_probability_bands=number_tuple(config["win_probability_bands"]),
        ticket_probability_bands=number_tuple(config["ticket_probability_bands"]),
    )
    provenance = experiment_provenance()
    predictions_path, predictions_sha256 = pinned_path(config, "predictions")
    manifest, predictions, delayed = read_stage_predictions(predictions_path, predictions_sha256)
    datamart_path, datamart_sha256 = pinned_path(config, "datamart")
    sources = cast(Mapping[str, Mapping[str, object] | None], manifest["inputs"])
    if cast(Mapping[str, object], sources["datamart"])["manifest_sha256"] != datamart_sha256:
        raise ValueError("the predictions were made from another datamart")
    if set(settings.score_years) - set(predictions.years.tolist()):
        raise ValueError("the predictions do not cover every scored year")
    labels, label_horses = stage_labels_from_table(
        read_asof_labels(datamart_path, manifest_sha256=datamart_sha256, years=settings.score_years)
    )
    print_progress("read", started, races=len(labels.race_ids))
    scores = evaluate_stages(
        predictions,
        cast(list[Mapping[str, object]], manifest["folds"]),
        labels,
        label_horses,
        settings,
        delayed=delayed,
    )
    report = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "inputs": {
            "predictions_manifest_sha256": predictions_sha256,
            "predictions_source_sha256": cast(Mapping[str, object], manifest["provenance"])[
                "source_sha256"
            ],
            "datamart_manifest_sha256": datamart_sha256,
            "delayed_datamart": sources["delayed_datamart"],
        },
        "config": config,
        "provenance": provenance,
        **scores,
    }
    with publish_directory(output_path) as staging:
        write_json(staging / "report.json", report, overwrite=False)
        report_sha256 = file_sha256(staging / "report.json")
    print_progress("publish", started)
    return (
        f"Evaluated stages: years={len(settings.score_years)} races={len(labels.race_ids)} "
        f"report_sha256={report_sha256}"
    )
