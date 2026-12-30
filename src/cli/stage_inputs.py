"""Share the pinned readers, progress lines and exit codes of the stage-model commands."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, cast

import typer

if TYPE_CHECKING:
    import pyarrow as pa

    from models.backends.lightgbm_stages import TreeSettings
    from models.dataset.combination_arrays import CombinationOutcomes
    from models.dataset.stage_arrays import StageInputs
    from models.experiments.betting_rule_fit import RaceResults
    from models.experiments.combination_odds import CombinationInputs
    from models.experiments.combination_odds_walk_forward import CombinationOddsSettings
    from models.experiments.odds_source import OddsSource
    from models.experiments.stage_models import StageTreeSettings
    from models.serialization.stage_predictions import StagePredictions


@dataclass(frozen=True)
class PredictedSource:
    """Hold saved predictions of some years with the manifests they came from.

    ``datamart`` is the identity that predictions record for their datamart.
    """

    source: OddsSource
    stage_manifest: Mapping[str, object]
    odds_manifest: Mapping[str, object]
    datamart: Mapping[str, object]

    @property
    def configs(self) -> tuple[Mapping[str, object], Mapping[str, object]]:
        """Return the settings that trained the stage models and the combination odds."""
        return (
            cast(Mapping[str, object], self.stage_manifest["config"]),
            cast(Mapping[str, object], self.odds_manifest["config"]),
        )

    def identities(self, config: Mapping[str, object]) -> dict[str, object]:
        """Return the pinned inputs as later manifests record them.

        The number of held races is left out: it counts the years that were read, so the
        same datamart would look different to two commands.
        """
        return {
            "datamart": {
                name: value for name, value in self.datamart.items() if name != "held_races"
            },
            **{
                name: {
                    "manifest_sha256": config[f"{name}_manifest_sha256"],
                    "source_sha256": cast(Mapping[str, object], manifest["provenance"])[
                        "source_sha256"
                    ],
                }
                for name, manifest in (
                    ("stage_predictions", self.stage_manifest),
                    ("combination_odds", self.odds_manifest),
                )
            },
        }


def run_command(command: str, work: Callable[[float], str]) -> None:
    """Run ``work`` with its start time, print its summary and map failures to exit codes."""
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


def print_progress(phase: str, started: float, **values: object) -> None:
    """Print one stderr line; ``seconds`` is the time since the command started."""
    fields = "".join(
        f" {key}={value:.1f}" if isinstance(value, float) else f" {key}={value}"
        for key, value in values.items()
    )
    typer.echo(f"phase={phase}{fields} seconds={perf_counter() - started:.1f}", err=True)


def pinned_path(config: Mapping[str, object], name: str) -> tuple[Path, str]:
    """Return a configured path and the SHA-256 that its manifest must have."""
    return Path(cast(str, config[f"{name}_path"])), cast(str, config[f"{name}_manifest_sha256"])


def number_tuple(values: object) -> tuple[float, ...]:
    """Return a configured list of numbers as floats."""
    return tuple(float(value) for value in cast(list[float], values))


def stage_tree_settings(config: Mapping[str, object]) -> StageTreeSettings:
    """Return the booster settings of the four stage models."""
    from configuration.stage_models import TREE_NAMES
    from models.experiments.stage_models import StageTreeSettings

    return StageTreeSettings(**{name: _tree_settings(config[name]) for name in TREE_NAMES})


def combination_odds_settings(config: Mapping[str, object]) -> CombinationOddsSettings:
    """Return the windows and the booster settings of the combination odds."""
    from models.dataset.combination_arrays import POOLS
    from models.experiments.combination_odds import PoolSettings
    from models.experiments.combination_odds_walk_forward import CombinationOddsSettings

    return CombinationOddsSettings(
        training_years=cast(int, config["training_years"]),
        payout_ratio_bands=cast(int, config["payout_ratio_bands"]),
        trio_blend_years=cast(int, config["trio_blend_years"]),
        pools={
            pool: PoolSettings(
                _tree_settings(config[pool]),
                cast(int | None, cast(Mapping[str, object], config[pool])["max_rows_per_year"]),
            )
            for pool in POOLS
        },
    )


def _tree_settings(value: object) -> TreeSettings:
    from models.backends.lightgbm_stages import TreeSettings

    tree = cast(Mapping[str, object], value)
    return TreeSettings(
        cast(Mapping[str, object], tree["lightgbm"]),
        cast(int, tree["num_boost_round"]),
        cast(int, tree["early_stopping_rounds"]),
    )


def read_stage_inputs(
    path: Path,
    manifest_sha256: str,
    years: Sequence[int],
    *,
    columns: Sequence[str] | None = None,
    quote_cutoff_minutes: int | None = None,
) -> tuple[StageInputs, dict[str, object]]:
    """Read datamart features with the identity that predictions record; never a label.

    ``columns`` limits the features; every column by default. Without a cutoff the datamart
    must hold the odds known at freeze.
    """
    from make_datamart.tables.asof import read_asof_features
    from make_features.asof_history.contract import ASOF_COLUMNS, FREEZE_OFFSET_MINUTES
    from models.serialization.stage_arrays import stage_inputs_from_tables

    cutoff = quote_cutoff_minutes or FREEZE_OFFSET_MINUTES
    names = [column.name for column in ASOF_COLUMNS] if columns is None else list(columns)
    read = read_asof_features(
        path,
        manifest_sha256=manifest_sha256,
        years=years,
        columns=names,
        quote_cutoff_minutes=cutoff,
    )
    snapshot = cast(Mapping[str, object], read.manifest["snapshot"])
    return stage_inputs_from_tables(read.rows, read.races, feature_columns=names), {
        "manifest_sha256": manifest_sha256,
        "snapshot_id": snapshot["snapshot_id"],
        "rules_sha256": read.manifest["rules_sha256"],
        "fitted_sha256": read.manifest["fitted_sha256"],
        "held_races": len(read.held),
        "quote_cutoff_minutes": cutoff,
    }


def read_stage_predictions(
    path: Path, manifest_sha256: str
) -> tuple[dict[str, object], StagePredictions, StagePredictions | None]:
    """Read saved stage predictions and their older-quote version, if any."""
    from models.serialization.stage_predictions import (
        DELAYED_FILE,
        PREDICTIONS_FILE,
        check_manifest,
        predictions_from_table,
    )

    manifest = check_manifest(read_pinned_manifest(path, manifest_sha256, "stage predictions"))
    folds = cast(list[Mapping[str, object]], manifest["folds"])
    files = cast(Mapping[str, object], manifest["files"])
    return (
        manifest,
        predictions_from_table(read_listed_table(path, manifest, PREDICTIONS_FILE), folds),
        predictions_from_table(read_listed_table(path, manifest, DELAYED_FILE), folds)
        if DELAYED_FILE in files
        else None,
    )


def read_combination_inputs(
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


def read_combination_outcomes(
    path: Path, manifest_sha256: str, years: Sequence[int], stage: StageInputs
) -> CombinationOutcomes:
    """Read the results of the leading races of ``stage`` that belong to ``years``."""
    from make_datamart.tables.asof import read_asof_combination_results
    from models.serialization.combination_arrays import combination_outcomes_from_table

    table = read_asof_combination_results(path, manifest_sha256=manifest_sha256, years=years)
    return combination_outcomes_from_table(
        table, stage.race_ids[: table.num_rows], stage.sizes[: table.num_rows]
    )


def read_predicted_source(
    config: Mapping[str, object],
    first_year: int,
    last_year: int,
    *,
    columns: Sequence[str] | None = None,
) -> PredictedSource:
    """Join the datamart, stage predictions and combination odds that a config pins.

    ``columns`` are the features to read, the freeze-time win odds by default. Years before
    the first combination odds have stage predictions only. No result is read.

    Raises:
        ValueError: If the three do not belong together or miss a year.
    """
    from models.experiments.odds_source import WIN_ODDS_COLUMN, OddsSource
    from models.serialization.combination_odds_predictions import (
        PREDICTIONS_FILE,
        check_manifest,
        predictions_from_table,
    )
    from models.serialization.stage_predictions import market_exponents

    stage_path, stage_digest = pinned_path(config, "stage_predictions")
    stage_manifest, predictions, _ = read_stage_predictions(stage_path, stage_digest)
    odds_path, odds_digest = pinned_path(config, "combination_odds")
    odds_manifest, folds = check_manifest(
        read_pinned_manifest(odds_path, odds_digest, "combination odds")
    )
    recorded = cast(Mapping[str, Mapping[str, object]], odds_manifest["inputs"])
    if recorded["stage_predictions"]["manifest_sha256"] != stage_digest:
        raise ValueError("the combination odds were made from other stage predictions")
    if last_year not in folds:
        raise ValueError(f"the combination odds do not cover {last_year}")
    inputs, identity = read_combination_inputs(
        config,
        stage_manifest,
        "datamart",
        predictions,
        (first_year, last_year),
        market_exponents(cast(list[Mapping[str, object]], stage_manifest["folds"])),
        (WIN_ODDS_COLUMN,) if columns is None else columns,
    )
    odds = predictions_from_table(
        read_listed_table(odds_path, odds_manifest, PREDICTIONS_FILE), sorted(folds)
    )
    return PredictedSource(OddsSource(inputs, odds, folds), stage_manifest, odds_manifest, identity)


def read_race_results(
    path: Path, manifest_sha256: str, years: Sequence[int], stage: StageInputs
) -> RaceResults:
    """Read the payouts and starters of exactly the races of ``stage``."""
    from make_datamart.tables.asof import read_asof_labels
    from models.experiments.betting_rule_fit import RaceResults
    from models.serialization.stage_arrays import stage_labels_from_table, starters_from_table

    table = read_asof_labels(path, manifest_sha256=manifest_sha256, years=years)
    labels, horses = stage_labels_from_table(table)
    if labels.race_ids != stage.race_ids or horses != stage.horse_ids:
        raise ValueError("labels do not match the predicted runners")
    return RaceResults(
        read_combination_outcomes(path, manifest_sha256, years, stage),
        starters_from_table(table),
        labels.label_usable_after,
    )


def read_pinned_manifest(path: Path, manifest_sha256: str, name: str) -> object:
    """Parse ``manifest.json`` after checking its SHA-256."""
    content = (path / "manifest.json").read_bytes()
    if hashlib.sha256(content).hexdigest() != manifest_sha256:
        raise ValueError(f"{name} manifest differs from its pinned SHA-256")
    return json.loads(content)


def read_listed_table(path: Path, manifest: Mapping[str, object], name: str) -> pa.Table:
    """Read a table whose SHA-256 and row count the manifest lists under ``files``."""
    from data.loader.file_hash import file_sha256
    from data.loader.read_parquet import read_parquet

    entry = cast(Mapping[str, Mapping[str, object]], manifest["files"])[name]
    if file_sha256(path / name) != entry["sha256"]:
        raise ValueError(f"{name} differs from its manifest")
    table = read_parquet(path / name)
    if table.num_rows != entry["rows"]:
        raise ValueError(f"{name} differs from its manifest")
    return table
