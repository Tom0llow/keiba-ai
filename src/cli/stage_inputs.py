"""Share the pinned readers, progress lines and exit codes of the stage-model commands."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, cast

import typer

if TYPE_CHECKING:
    import pyarrow as pa

    from models.dataset.stage_arrays import StageInputs
    from models.serialization.stage_predictions import StagePredictions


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
