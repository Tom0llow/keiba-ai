"""Predict the stage models year by year, and score saved predictions (ADR-062).

The two steps are separate commands on purpose. Prediction takes long and publishes no
loss; scoring opens the results of the requested years only, so that the years kept for a
single scoring stay closed until then.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Annotated, cast

import typer

if TYPE_CHECKING:
    import pyarrow as pa

    from models.dataset.stage_arrays import StageInputs
    from models.serialization.stage_predictions import StagePredictions

_CONFIG_DIR = Path("configs/stage_models")
_SHARED_IDENTITY = ("snapshot_id", "rules_sha256", "fitted_sha256")


def model_predict_stages_yearly(
    output_path: Annotated[Path, typer.Option("--output")],
    config_dir: Annotated[Path, typer.Option("--config-dir")] = _CONFIG_DIR,
    config_name: Annotated[str, typer.Option("--config-name")] = "predict",
    overrides: Annotated[list[str] | None, typer.Option("--override")] = None,
) -> None:
    """Train the place models for every purchase year and save out-of-sample predictions."""
    _run(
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
    _run(
        "model evaluate-stages",
        lambda started: _evaluate(output_path, config_dir, config_name, overrides or [], started),
    )


def _run(command: str, work: Callable[[float], str]) -> None:
    try:
        summary = work(perf_counter())
    except KeyboardInterrupt as exc:
        typer.echo(f"{command} failed: interrupted", err=True)
        raise typer.Exit(code=130) from exc
    except Exception as exc:
        # Every failure, expected or not, removes staging and reports one line.
        typer.echo(f"{command} failed: {' '.join(str(exc).split())}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(summary)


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
    path, digest = _pinned(config, "datamart")
    first_year = settings.winner_train_start_year
    inputs, identity = _read_inputs(path, digest, range(first_year, last_year + 1))
    # The last purchase year needs no result; its label file stays closed.
    labels, label_horses = stage_labels_from_table(
        read_asof_labels(path, manifest_sha256=digest, years=range(first_year, last_year))
    )
    if label_horses != inputs.horse_ids[: len(label_horses)]:
        raise ValueError("labels do not match the feature rows")
    delayed = None
    identities: dict[str, object] = {
        "datamart": {**identity, "quote_cutoff_minutes": FREEZE_OFFSET_MINUTES},
        "delayed_datamart": None,
    }
    if config["delayed_datamart_path"] is not None:
        path, digest = _pinned(config, "delayed_datamart")
        cutoff = cast(int, config["delayed_quote_cutoff_minutes"])
        if cutoff <= FREEZE_OFFSET_MINUTES:
            raise ValueError("delayed_quote_cutoff_minutes must exceed the freeze offset")
        late_years = range(settings.winner_first_year, last_year + 1)
        delayed, late_identity = _read_inputs(path, digest, late_years, cutoff)
        # Otherwise a change of the data would look like the cost of late odds.
        if any(late_identity[name] != identity[name] for name in _SHARED_IDENTITY):
            raise ValueError("the two datamarts must share their snapshot, rules and fitted values")
        identities["delayed_datamart"] = {**late_identity, "quote_cutoff_minutes": cutoff}
    _progress("read", started, races=len(inputs.race_ids), rows=len(inputs.horse_ids))
    result = predict_yearly(
        inputs,
        labels,
        settings,
        delayed=delayed,
        progress=lambda values: _progress("year", started, **values),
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
        _read_predictions(staging, manifest_sha256)
    _progress("publish", started)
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
        win_probability_bands=_floats(config["win_probability_bands"]),
        ticket_probability_bands=_floats(config["ticket_probability_bands"]),
    )
    provenance = experiment_provenance()
    predictions_path, predictions_sha256 = _pinned(config, "predictions")
    manifest, predictions, delayed = _read_predictions(predictions_path, predictions_sha256)
    datamart_path, datamart_sha256 = _pinned(config, "datamart")
    sources = cast(Mapping[str, Mapping[str, object] | None], manifest["inputs"])
    if cast(Mapping[str, object], sources["datamart"])["manifest_sha256"] != datamart_sha256:
        raise ValueError("the predictions were made from another datamart")
    if set(settings.score_years) - set(predictions.years.tolist()):
        raise ValueError("the predictions do not cover every scored year")
    labels, label_horses = stage_labels_from_table(
        read_asof_labels(datamart_path, manifest_sha256=datamart_sha256, years=settings.score_years)
    )
    _progress("read", started, races=len(labels.race_ids))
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
    _progress("publish", started)
    return (
        f"Evaluated stages: years={len(settings.score_years)} races={len(labels.race_ids)} "
        f"report_sha256={report_sha256}"
    )


def _read_inputs(
    path: Path, manifest_sha256: str, years: range, quote_cutoff_minutes: int | None = None
) -> tuple[StageInputs, dict[str, object]]:
    from make_datamart.tables.asof import read_asof_features
    from make_features.asof_history.contract import ASOF_COLUMNS, FREEZE_OFFSET_MINUTES
    from models.serialization.stage_arrays import stage_inputs_from_tables

    read = read_asof_features(
        path,
        manifest_sha256=manifest_sha256,
        years=years,
        quote_cutoff_minutes=quote_cutoff_minutes or FREEZE_OFFSET_MINUTES,
    )
    inputs = stage_inputs_from_tables(
        read.rows, read.races, feature_columns=[column.name for column in ASOF_COLUMNS]
    )
    snapshot = cast(Mapping[str, object], read.manifest["snapshot"])
    return inputs, {
        "manifest_sha256": manifest_sha256,
        "snapshot_id": snapshot["snapshot_id"],
        "rules_sha256": read.manifest["rules_sha256"],
        "fitted_sha256": read.manifest["fitted_sha256"],
        "held_races": len(read.held),
    }


def _read_predictions(
    path: Path, manifest_sha256: str
) -> tuple[dict[str, object], StagePredictions, StagePredictions | None]:
    from data.loader.file_hash import file_sha256
    from data.loader.read_parquet import read_parquet
    from models.serialization.stage_predictions import (
        DELAYED_FILE,
        PREDICTIONS_FILE,
        check_manifest,
        predictions_from_table,
    )

    content = (path / "manifest.json").read_bytes()
    if hashlib.sha256(content).hexdigest() != manifest_sha256:
        raise ValueError("stage predictions manifest differs from its pinned SHA-256")
    manifest = check_manifest(json.loads(content))
    files = cast(Mapping[str, Mapping[str, object]], manifest["files"])
    folds = cast(list[Mapping[str, object]], manifest["folds"])

    def read(name: str) -> pa.Table:
        if file_sha256(path / name) != files[name]["sha256"]:
            raise ValueError(f"{name} differs from the stage predictions manifest")
        table = read_parquet(path / name)
        if table.num_rows != files[name]["rows"]:
            raise ValueError(f"{name} differs from the stage predictions manifest")
        return table

    return (
        manifest,
        predictions_from_table(read(PREDICTIONS_FILE), folds),
        predictions_from_table(read(DELAYED_FILE), folds) if DELAYED_FILE in files else None,
    )


def _pinned(config: Mapping[str, object], name: str) -> tuple[Path, str]:
    return Path(cast(str, config[f"{name}_path"])), cast(str, config[f"{name}_manifest_sha256"])


def _floats(values: object) -> tuple[float, ...]:
    return tuple(float(value) for value in cast(list[float], values))


def _progress(phase: str, started: float, **values: object) -> None:
    """Print one stderr line; ``seconds`` is the time since the command started."""
    fields = "".join(
        f" {key}={value:.1f}" if isinstance(value, float) else f" {key}={value}"
        for key, value in values.items()
    )
    typer.echo(f"phase={phase}{fields} seconds={perf_counter() - started:.1f}", err=True)
