"""Fit the values of the betting rules, and check a purchase year with them (ADR-068).

The two steps are separate commands. Fitting never opens a result of the purchase year and
reports no recovery rate; the check first makes sure that all seeds belong together and only
then opens the results of its one year.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, cast

import typer

from cli.stage_inputs import (
    pinned_path,
    print_progress,
    read_pinned_manifest,
    read_predicted_source,
    read_race_results,
    run_command,
)

_CONFIG_DIR = Path("configs/betting_rule")


def model_fit_betting_rule(
    output_path: Annotated[Path, typer.Option("--output")],
    config_dir: Annotated[Path, typer.Option("--config-dir")] = _CONFIG_DIR,
    config_name: Annotated[str, typer.Option("--config-name")] = "fit",
    overrides: Annotated[list[str] | None, typer.Option("--override")] = None,
) -> None:
    """Fit both betting rules for one purchase year from the results of earlier years."""
    run_command(
        "model fit-betting-rule",
        lambda started: _fit(output_path, config_dir, config_name, overrides or [], started),
    )


def model_evaluate_betting_rule(
    output_path: Annotated[Path, typer.Option("--output")],
    config_dir: Annotated[Path, typer.Option("--config-dir")] = _CONFIG_DIR,
    config_name: Annotated[str, typer.Option("--config-name")] = "confirm",
    overrides: Annotated[list[str] | None, typer.Option("--override")] = None,
) -> None:
    """Check one purchase year with every training seed against the fixed criterion."""
    run_command(
        "model evaluate-betting-rule",
        lambda started: _evaluate(output_path, config_dir, config_name, overrides or [], started),
    )


def _fit(
    output_path: Path, config_dir: Path, config_name: str, overrides: list[str], started: float
) -> str:
    # Keep Hydra, NumPy and Arrow out of imports and CLI help.
    from datetime import datetime

    from configuration.betting_rule import load_rule_fit_config, require_clock
    from data.loader.file_hash import file_sha256
    from data.saver.write_json import write_json
    from data.storage.directory_publisher import publish_directory, require_new_output
    from models.experiments.betting_rule_fit import RuleFitSettings, fit_rule_values
    from models.experiments.provenance import experiment_provenance
    from models.serialization.betting_rule import (
        build_values_manifest,
        check_values_manifest,
        training_seed,
    )

    require_new_output(output_path)
    config = load_rule_fit_config(config_dir, config_name=config_name, overrides=overrides)
    settings = RuleFitSettings(
        purchase_year=cast(int, config["purchase_year"]),
        first_fit_year=cast(int, config["first_fit_year"]),
        scale_years=cast(int, config["scale_years"]),
    )
    provenance = experiment_provenance()
    year = settings.purchase_year
    predicted = read_predicted_source(config, settings.first_fit_year, year - 1)
    openings = {
        cast(int, fold["purchase_year"]): cast(str, fold["first_freeze_at"])
        for fold in cast(list[Mapping[str, object]], predicted.stage_manifest["folds"])
    }
    given = config["first_freeze_at"]
    if (given is None) != (year in openings):
        raise ValueError(
            "first_freeze_at must be given exactly when the predictions stop before the "
            "purchase year"
        )
    first_freeze_at = (
        datetime.fromisoformat(openings[year])
        if given is None
        else require_clock(given, "first_freeze_at")
    )
    seed = training_seed(*predicted.configs)
    path, digest = pinned_path(config, "datamart")
    # The purchase year itself is not in the range, so its results stay closed.
    years = range(settings.first_fit_year, year)
    results = read_race_results(path, digest, years, predicted.source.inputs.stage)
    print_progress("read", started, races=len(results.label_usable_after))
    fitted = fit_rule_values(predicted.source, results, first_freeze_at, settings)
    print_progress("fit", started, races=fitted.fitted_races)
    manifest = build_values_manifest(
        fitted,
        purchase_year=year,
        first_freeze_at=first_freeze_at,
        inputs={"seed": seed, **predicted.identities(config)},
        config=config,
        provenance=provenance,
    )
    with publish_directory(output_path) as staging:
        write_json(staging / "manifest.json", manifest, overwrite=False)
        manifest_sha256 = file_sha256(staging / "manifest.json")
        # The published values must pass the reader that later commands use.
        check_values_manifest(read_pinned_manifest(staging, manifest_sha256, "rule values"))
    return (
        f"Fitted betting rules: purchase_year={year} seed={seed} "
        f"races={fitted.fitted_races} manifest_sha256={manifest_sha256}"
    )


def _evaluate(
    output_path: Path, config_dir: Path, config_name: str, overrides: list[str], started: float
) -> str:
    from configuration.betting_rule import load_rule_check_config
    from data.loader.file_hash import file_sha256
    from data.saver.write_json import write_json
    from data.saver.write_parquet import write_parquet
    from data.storage.directory_publisher import publish_directory, require_new_output
    from make_datamart.tables.asof import read_asof_combination_results, read_asof_features
    from models.evaluation.stage_metrics import BootstrapSettings
    from models.experiments.betting_rule_evaluation import (
        CheckSettings,
        PurchaseYearResults,
        SeedRun,
        check_purchase_year,
    )
    from models.experiments.odds_source import WIN_ODDS_COLUMN
    from models.experiments.provenance import experiment_provenance
    from models.serialization.betting_rule import (
        BETS_FILE,
        BETS_SCHEMA,
        EVALUATION_FORMAT,
        EVALUATION_FORMAT_VERSION,
        SPREAD_FILE,
        SPREAD_SCHEMA,
        check_values_manifest,
        model_definition,
        rows_table,
        training_seed,
    )

    require_new_output(output_path)
    config = load_rule_check_config(config_dir, config_name=config_name, overrides=overrides)
    bootstrap = cast(Mapping[str, float], config["bootstrap"])
    year = cast(int, config["purchase_year"])
    settings = CheckSettings(
        purchase_year=year,
        minimum_recovery=cast(float, config["minimum_recovery"]),
        minimum_passing_seeds=cast(int, config["minimum_passing_seeds"]),
        bootstrap=BootstrapSettings(
            int(bootstrap["resamples"]), int(bootstrap["seed"]), float(bootstrap["confidence"])
        ),
    )
    provenance = experiment_provenance()
    runs: list[SeedRun] = []
    identities: list[dict[str, object]] = []
    shared: dict[str, object] = {}
    datamarts: list[tuple[Path, str]] = []
    for seed, run in zip(
        cast(list[int], config["seeds"]),
        cast(list[Mapping[str, object]], config["runs"]),
        strict=True,
    ):
        path, digest = pinned_path(run, "values")
        manifest, rules = check_values_manifest(read_pinned_manifest(path, digest, "rule values"))
        if rules.purchase_year != year:
            raise ValueError(f"the values of seed {seed} belong to another purchase year")
        # The values record where their inputs lie, and pin them.
        inputs_config = cast(Mapping[str, object], manifest["config"])
        predicted = read_predicted_source(inputs_config, year, year)
        recorded = cast(Mapping[str, object], manifest["inputs"])
        if recorded != {"seed": seed, **predicted.identities(inputs_config)}:
            raise ValueError(f"the values of seed {seed} were fitted on other inputs")
        if training_seed(*predicted.configs) != seed:
            raise ValueError(f"the predictions of seed {seed} were trained with another seed")
        common = {
            "datamart": recorded["datamart"],
            "definition": model_definition(*predicted.configs),
            "fit_years": [inputs_config["first_fit_year"], inputs_config["scale_years"]],
        }
        if shared and shared != common:
            raise ValueError(f"seed {seed} has another datamart, model definition or fit window")
        shared = common
        datamarts.append(pinned_path(inputs_config, "datamart"))
        runs.append(SeedRun(seed, predicted.source, rules.sided, rules.uniform))
        identities.append({**recorded, "values_manifest_sha256": digest})
        print_progress("read", started, seed=seed)
    # Every run belongs to the same check. Only now are the results of the year opened.
    path, digest = datamarts[0]
    results = read_race_results(path, digest, [year], runs[0].source.inputs.stage)
    held = read_asof_features(
        path, manifest_sha256=digest, years=[year], columns=[WIN_ODDS_COLUMN]
    ).held
    unlisted = read_asof_combination_results(path, manifest_sha256=digest, years=[year])
    checked = check_purchase_year(
        runs,
        PurchaseYearResults(
            results.outcomes,
            results.started,
            held,
            sum(cast(list[int], unlisted["unlisted_payouts"].to_pylist())),
        ),
        settings,
    )
    tables = {
        BETS_FILE: rows_table(checked.bets, BETS_SCHEMA),
        SPREAD_FILE: rows_table(checked.spread, SPREAD_SCHEMA),
    }
    with publish_directory(output_path) as staging:
        files = {}
        for name, table in tables.items():
            write_parquet(table, staging / name)
            files[name] = {"sha256": file_sha256(staging / name), "rows": table.num_rows}
        report = {
            "format": EVALUATION_FORMAT,
            "format_version": EVALUATION_FORMAT_VERSION,
            "inputs": {**shared, "runs": identities},
            "config": config,
            "files": files,
            "provenance": provenance,
            **checked.report,
        }
        write_json(staging / "report.json", report, overwrite=False)
        report_sha256 = file_sha256(staging / "report.json")
    print_progress("publish", started)
    evaluated = cast(Mapping[str, object], checked.report["races"])["evaluated"]
    return (
        f"Checked betting rules: purchase_year={year} seeds={len(runs)} races={evaluated} "
        f"report_sha256={report_sha256}"
    )
