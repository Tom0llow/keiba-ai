"""Predict final quinella, wide and trio odds year by year, and score them (ADR-064).

As for the stage models, the two steps are separate commands: prediction publishes no error,
and scoring opens the results of the requested years only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, cast

import typer

from cli.stage_inputs import (
    number_tuple,
    pinned_path,
    print_progress,
    read_listed_table,
    read_pinned_manifest,
    read_stage_inputs,
    read_stage_predictions,
    run_command,
)

if TYPE_CHECKING:
    from models.dataset.combination_arrays import CombinationOutcomes
    from models.dataset.stage_arrays import StageInputs
    from models.experiments.combination_odds import CombinationInputs
    from models.serialization.stage_predictions import StagePredictions

_CONFIG_DIR = Path("configs/combination_odds")


def model_predict_combination_odds_yearly(
    output_path: Annotated[Path, typer.Option("--output")],
    config_dir: Annotated[Path, typer.Option("--config-dir")] = _CONFIG_DIR,
    config_name: Annotated[str, typer.Option("--config-name")] = "predict",
    overrides: Annotated[list[str] | None, typer.Option("--override")] = None,
) -> None:
    """Train the combination odds for every purchase year and save out-of-sample predictions."""
    run_command(
        "model predict-combination-odds-yearly",
        lambda started: _predict(output_path, config_dir, config_name, overrides or [], started),
    )


def model_evaluate_combination_odds(
    output_path: Annotated[Path, typer.Option("--output")],
    config_dir: Annotated[Path, typer.Option("--config-dir")] = _CONFIG_DIR,
    config_name: Annotated[str, typer.Option("--config-name")] = "develop",
    overrides: Annotated[list[str] | None, typer.Option("--override")] = None,
) -> None:
    """Score saved combination odds and the blended probabilities in the configured years."""
    run_command(
        "model evaluate-combination-odds",
        lambda started: _evaluate(output_path, config_dir, config_name, overrides or [], started),
    )


def _predict(
    output_path: Path, config_dir: Path, config_name: str, overrides: list[str], started: float
) -> str:
    # Keep Hydra, NumPy, Arrow and LightGBM out of imports and CLI help.
    from configuration.combination_odds import load_combination_prediction_config
    from data.loader.file_hash import file_sha256
    from data.saver.write_json import write_json
    from data.saver.write_parquet import write_parquet
    from data.storage.directory_publisher import publish_directory, require_new_output
    from make_datamart.tables.asof import read_asof_labels
    from models.backends.lightgbm_stages import TreeSettings
    from models.dataset.combination_arrays import POOLS
    from models.experiments.combination_odds import FEATURE_COLUMNS, PoolSettings
    from models.experiments.combination_odds_walk_forward import (
        CombinationOddsSettings,
        predict_combination_odds_yearly,
    )
    from models.experiments.provenance import experiment_provenance
    from models.serialization.combination_odds_predictions import (
        DELAYED_FILE,
        PREDICTIONS_FILE,
        build_manifest,
        check_manifest,
        predictions_from_table,
    )
    from models.serialization.stage_arrays import stage_labels_from_table
    from models.serialization.stage_predictions import market_exponents

    require_new_output(output_path)
    config = load_combination_prediction_config(
        config_dir, config_name=config_name, overrides=overrides
    )
    pools = {}
    for pool in POOLS:
        values = cast(Mapping[str, object], config[pool])
        trees = TreeSettings(
            cast(Mapping[str, object], values["lightgbm"]),
            cast(int, values["num_boost_round"]),
            cast(int, values["early_stopping_rounds"]),
        )
        pools[pool] = PoolSettings(trees, cast(int | None, values["max_rows_per_year"]))
    settings = CombinationOddsSettings(
        training_years=cast(int, config["training_years"]),
        payout_ratio_bands=cast(int, config["payout_ratio_bands"]),
        trio_blend_years=cast(int, config["trio_blend_years"]),
        pools=pools,
    )
    # Record the code that runs, before the long read and training.
    provenance = experiment_provenance()
    stage_path, stage_digest = pinned_path(config, "stage_predictions")
    stage_manifest, predictions, late_predictions = read_stage_predictions(stage_path, stage_digest)
    folds = cast(list[Mapping[str, object]], stage_manifest["folds"])
    exponents = market_exponents(folds)
    first_year, last_year = int(predictions.years[0]), cast(int, config["last_year"])
    first_placed = min(cast(int, fold["purchase_year"]) for fold in folds if fold["stages"])
    if last_year < first_placed:
        raise ValueError(f"last_year must be {first_placed}, the first with place models, or later")
    inputs, identity = _combination_inputs(
        config,
        stage_manifest,
        "datamart",
        predictions,
        (first_year, last_year),
        exponents,
        FEATURE_COLUMNS,
    )
    path, digest = pinned_path(config, "datamart")
    # The last purchase year needs no result; its files stay closed.
    known_years = range(first_year, last_year)
    labels, label_horses = stage_labels_from_table(
        read_asof_labels(path, manifest_sha256=digest, years=known_years)
    )
    if label_horses != inputs.stage.horse_ids[: len(label_horses)]:
        raise ValueError("labels do not match the feature rows")
    outcomes = _outcomes(path, digest, known_years, inputs.stage)
    delayed, late_identity = None, None
    if config["delayed_datamart_path"] is not None:
        if late_predictions is None:
            raise ValueError("the stage predictions have no older-quote version")
        delayed, late_identity = _combination_inputs(
            config,
            stage_manifest,
            "delayed_datamart",
            late_predictions,
            (first_placed, last_year),
            exponents,
            FEATURE_COLUMNS,
        )
    print_progress("read", started, races=len(inputs.stage.race_ids))
    result = predict_combination_odds_yearly(
        inputs,
        labels.label_usable_after,
        outcomes,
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
        stage_provenance = cast(Mapping[str, object], stage_manifest["provenance"])
        manifest = build_manifest(
            inputs={
                "stage_predictions": {
                    "manifest_sha256": stage_digest,
                    "source_sha256": stage_provenance["source_sha256"],
                },
                "datamart": identity,
                "delayed_datamart": late_identity,
            },
            config=config,
            folds=result.folds,
            files=files,
            provenance=provenance,
        )
        write_json(staging / "manifest.json", manifest, overwrite=False)
        manifest_sha256 = file_sha256(staging / "manifest.json")
        # The published files must pass the reader that later commands use.
        published, odds_folds = check_manifest(
            read_pinned_manifest(staging, manifest_sha256, "combination odds")
        )
        for name in tables:
            predictions_from_table(read_listed_table(staging, published, name), sorted(odds_folds))
    print_progress("publish", started)
    return (
        f"Predicted combination odds: years={len(result.folds)} "
        f"races={result.predictions.num_rows} manifest_sha256={manifest_sha256}"
    )


def _evaluate(
    output_path: Path, config_dir: Path, config_name: str, overrides: list[str], started: float
) -> str:
    from configuration.combination_odds import load_combination_evaluation_config
    from data.loader.file_hash import file_sha256
    from data.saver.write_json import write_json
    from data.storage.directory_publisher import publish_directory, require_new_output
    from make_datamart.tables.asof import read_asof_labels
    from models.evaluation.stage_metrics import BootstrapSettings
    from models.experiments.combination_odds_evaluation import (
        FORMAT,
        FORMAT_VERSION,
        WIN_ODDS_COLUMN,
        OddsEvaluationSettings,
        OddsSource,
        evaluate_combination_odds,
    )
    from models.experiments.provenance import experiment_provenance
    from models.serialization.combination_odds_predictions import (
        DELAYED_FILE,
        PREDICTIONS_FILE,
        check_manifest,
        predictions_from_table,
    )
    from models.serialization.stage_arrays import stage_labels_from_table

    require_new_output(output_path)
    config = load_combination_evaluation_config(
        config_dir, config_name=config_name, overrides=overrides
    )
    bootstrap = cast(Mapping[str, float], config["bootstrap"])
    settings = OddsEvaluationSettings(
        score_years=tuple(cast(list[int], config["score_years"])),
        bootstrap=BootstrapSettings(
            int(bootstrap["resamples"]), int(bootstrap["seed"]), float(bootstrap["confidence"])
        ),
        odds_bands=number_tuple(config["odds_bands"]),
        win_probability_bands=number_tuple(config["win_probability_bands"]),
        ticket_probability_bands=number_tuple(config["ticket_probability_bands"]),
    )
    provenance = experiment_provenance()
    odds_path, odds_digest = pinned_path(config, "predictions")
    manifest, folds = check_manifest(
        read_pinned_manifest(odds_path, odds_digest, "combination odds")
    )
    stage_path, stage_digest = pinned_path(config, "stage_predictions")
    stage_manifest, predictions, late_predictions = read_stage_predictions(stage_path, stage_digest)
    recorded = cast(Mapping[str, Mapping[str, object] | None], manifest["inputs"])
    if cast(Mapping[str, object], recorded["stage_predictions"])["manifest_sha256"] != stage_digest:
        raise ValueError("the combination odds were made from other stage predictions")
    years = settings.score_years
    if set(years) - set(folds):
        raise ValueError("the predictions do not cover every scored year")
    exponents = {year: fold.market_exponents for year, fold in folds.items()}

    def source(name: str, file: str, stage_side: StagePredictions) -> OddsSource:
        if recorded[name] is None:
            raise ValueError("the combination odds have no older-quote version")
        inputs, _ = _combination_inputs(
            config,
            stage_manifest,
            name,
            stage_side,
            (years[0], years[-1]),
            exponents,
            (WIN_ODDS_COLUMN,),
        )
        table = read_listed_table(odds_path, manifest, file)
        return OddsSource(inputs, predictions_from_table(table, sorted(folds)), folds)

    normal = source("datamart", PREDICTIONS_FILE, predictions)
    delayed = None
    if config["delayed_datamart_path"] is not None:
        if late_predictions is None:
            raise ValueError("the stage predictions have no older-quote version")
        delayed = source("delayed_datamart", DELAYED_FILE, late_predictions)
    path, digest = pinned_path(config, "datamart")
    labels, label_horses = stage_labels_from_table(
        read_asof_labels(path, manifest_sha256=digest, years=years)
    )
    outcomes = _outcomes(path, digest, years, normal.inputs.stage)
    print_progress("read", started, races=len(labels.race_ids))
    scores = evaluate_combination_odds(
        normal, labels, label_horses, outcomes, settings, delayed=delayed
    )
    report = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "inputs": {
            "predictions_manifest_sha256": odds_digest,
            "predictions_source_sha256": cast(Mapping[str, object], manifest["provenance"])[
                "source_sha256"
            ],
            **recorded,
            # The predictions may hold an older-quote version that this run left out.
            "delayed_datamart": None if delayed is None else recorded["delayed_datamart"],
        },
        "config": config,
        "provenance": provenance,
        **scores,
    }
    with publish_directory(output_path) as staging:
        write_json(staging / "report.json", report, overwrite=False)
        report_sha256 = file_sha256(staging / "report.json")
    print_progress("publish", started)
    scored = sum(
        cast(int, row["predicted"]) for row in cast(list[Mapping[str, object]], scores["races"])
    )
    return (
        f"Evaluated combination odds: years={len(years)} races={scored} "
        f"report_sha256={report_sha256}"
    )


def _combination_inputs(
    config: Mapping[str, object],
    stage_manifest: Mapping[str, object],
    name: str,
    predictions: StagePredictions,
    years: tuple[int, int],
    exponents: Mapping[int, tuple[float, float]],
    columns: Sequence[str],
) -> tuple[CombinationInputs, dict[str, object]]:
    """Join the datamart called ``name`` with the stage predictions made from it."""
    from make_datamart.tables.asof import read_asof_quinella
    from models.experiments.combination_odds import CombinationInputs
    from models.serialization.combination_arrays import quinella_quotes_from_table
    from models.serialization.stage_predictions import predictions_of_years

    path, digest = pinned_path(config, name)
    recorded = cast(Mapping[str, Mapping[str, object] | None], stage_manifest["inputs"])[name]
    if recorded is None or recorded["manifest_sha256"] != digest:
        raise ValueError(f"the stage predictions were made from another {name}")
    first, last = years
    chosen = predictions_of_years(predictions, first, last)
    cutoff = cast(int, recorded["quote_cutoff_minutes"])
    stage, identity = read_stage_inputs(
        path, digest, range(first, last + 1), columns=columns, quote_cutoff_minutes=cutoff
    )
    quinella = read_asof_quinella(
        path,
        manifest_sha256=digest,
        years=range(first, last + 1),
        quote_cutoff_minutes=cutoff,
    )
    quotes = quinella_quotes_from_table(quinella, stage.race_ids, stage.sizes)
    return CombinationInputs(stage, chosen, quotes, exponents), identity


def _outcomes(
    path: Path, manifest_sha256: str, years: Sequence[int], stage: StageInputs
) -> CombinationOutcomes:
    """Read the results of the leading races of ``stage`` that belong to ``years``."""
    from make_datamart.tables.asof import read_asof_combination_results
    from models.serialization.combination_arrays import combination_outcomes_from_table

    table = read_asof_combination_results(path, manifest_sha256=manifest_sha256, years=years)
    return combination_outcomes_from_table(
        table, stage.race_ids[: table.num_rows], stage.sizes[: table.num_rows]
    )
