"""Build and atomically publish the as-of history datamart (ADR-060).

The rules are fixed in ``make_features.asof_history.contract``; there is nothing to
tune, so no Hydra config is read. ``--quote-cutoff-minutes`` is not a rule: it simulates a
late odds feed to evaluate a model, and its output never trains one.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Annotated

import typer

_COMMAND = "datamart build-asof"


def datamart_build_asof(
    processed_root: Annotated[Path, typer.Option("--processed-root")],
    snapshot_id: Annotated[str, typer.Option("--snapshot-id")],
    target_start: Annotated[
        datetime, typer.Option("--target-start", formats=["%Y-%m-%d"], help="First race date.")
    ],
    target_end: Annotated[
        datetime, typer.Option("--target-end", formats=["%Y-%m-%d"], help="Last race date.")
    ],
    output_path: Annotated[Path, typer.Option("--output")],
    quote_cutoff_minutes: Annotated[
        int,
        typer.Option(
            "--quote-cutoff-minutes",
            help="Ignore odds published later than this before the start. Evaluation only.",
        ),
    ] = 5,
) -> None:
    """Calculate the stage-model features, odds and results, and publish yearly Parquet."""
    started = perf_counter()
    try:
        summary = _build(
            processed_root,
            snapshot_id,
            target_start,
            target_end,
            output_path,
            quote_cutoff_minutes,
            started,
        )
    except KeyboardInterrupt as exc:
        typer.echo(f"{_COMMAND} failed: interrupted", err=True)
        raise typer.Exit(code=130) from exc
    except Exception as exc:
        # Every failure, expected or not, removes staging and reports one line.
        typer.echo(f"{_COMMAND} failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Built as-of datamart: {summary}")


def _build(
    processed_root: Path,
    snapshot_id: str,
    target_start: datetime,
    target_end: datetime,
    output_path: Path,
    quote_cutoff_minutes: int,
    started: float,
) -> str:
    # Imported here so that importing or helping this CLI loads no calculation module.
    from data.loader.fixed_snapshot import FixedSnapshot
    from data.storage.directory_publisher import publish_directory, require_new_output
    from make_datamart.asof_builder import (
        AsofDatamartBuilder,
        validate_quote_cutoff,
        validate_target_period,
    )
    from make_datamart.combination_results import RESULT_COLUMNS, decode_combination_results
    from make_datamart.tables.asof import AsofDatamartWriter
    from make_features.asof_history import contract, source
    from models.experiments.provenance import experiment_provenance

    require_new_output(output_path)
    if output_path.resolve().is_relative_to(processed_root.expanduser().resolve()):
        raise ValueError("as-of datamart output must stay outside processed_root")
    first, last = target_start.date(), target_end.date()
    validate_target_period(first, last)
    validate_quote_cutoff(quote_cutoff_minutes)
    snapshot = FixedSnapshot(processed_root, snapshot_id=snapshot_id)
    o1, o2 = "ARCHIVE_O1_ODDS_TANFUKUWAKU", "ARCHIVE_O2_ODDS_UMAREN"
    workout_tables = [spec.table for spec in contract.WORKOUTS]
    snapshot.pin(
        ("NL_RA_RACE", "NL_SE_RACE_UMA", "NL_UM_UMA", *workout_tables, o1, o2, *RESULT_COLUMNS)
    )
    _progress("hash", started)
    provenance = experiment_provenance()

    period = (contract.HISTORY_FIRST_YEAR, last.year)
    venues = contract.CENTRAL_VENUES
    race_rows = snapshot.read_table(
        "NL_RA_RACE", columns=source.RACE_COLUMNS, years=period, venues=venues
    )
    races = source.decode_races(race_rows)
    entries = source.decode_entries(
        snapshot.read_table(
            "NL_SE_RACE_UMA", columns=source.ENTRY_COLUMNS, years=period, venues=venues
        ),
        snapshot.read_table("NL_UM_UMA", columns=source.PEDIGREE_COLUMNS),
        races,
    )
    workouts = {
        spec.tag: source.decode_workouts(
            snapshot.read_table(
                spec.table,
                columns=(*source.WORKOUT_KEY_COLUMNS, spec.total_column, spec.last_column),
            ),
            total_column=spec.total_column,
            last_column=spec.last_column,
            total_range=contract.WORKOUT_TOTAL_RANGE,
            last_range=contract.WORKOUT_LAST_RANGE,
            entries=entries,
        )
        for spec in contract.WORKOUTS
    }
    _progress("read", started, races=len(races), entries=len(entries))
    builder = AsofDatamartBuilder(
        races,
        entries,
        workouts,
        unused=source.find_unused_races(race_rows),
        target_start=first,
        target_end=last,
        quote_cutoff_minutes=quote_cutoff_minutes,
    )
    _progress("base", started)
    win_place = snapshot.publication_reader(
        o1,
        key_columns=source.KEY_COLUMNS,
        value_columns=source.WIN_PLACE_COLUMNS,
        venues=venues,
    )
    quinella = snapshot.publication_reader(
        o2, key_columns=source.KEY_COLUMNS, value_columns=source.QUINELLA_COLUMNS, venues=venues
    )
    totals = {"races": 0, "rows": 0, "held": 0}
    with publish_directory(output_path) as staging:
        writer = AsofDatamartWriter(staging)
        for year in builder.years:
            year_started = perf_counter()
            chosen = builder.publications(win_place.scan_table(year), year, contract.QUOTE_LEADS)
            quotes = source.decode_win_place(win_place.read_pairs_table(year, chosen))
            chosen = builder.publications(quinella.scan_table(year), year, contract.QUINELLA_LEADS)
            pairs = source.decode_quinella(quinella.read_pairs_table(year, chosen))
            results = decode_combination_results(
                {
                    name: snapshot.read_table(
                        name, columns=columns, years=(year, year), venues=venues
                    )
                    for name, columns in RESULT_COLUMNS.items()
                }
            )
            output = builder.build_year(year, quotes, pairs, results)
            writer.write_year(output)
            totals["races"] += output.races.num_rows
            totals["rows"] += output.rows.num_rows
            totals["held"] += len(output.held)
            _progress(
                "year",
                year_started,
                year=year,
                races=output.races.num_rows,
                rows=output.rows.num_rows,
                held=len(output.held),
            )
        manifest = builder.manifest(snapshot=snapshot.manifest())
        manifest_sha256 = writer.finish(manifest, provenance=provenance)
        _progress("validate", started)
    _progress("publish", started)
    return (
        f"years={len(builder.years)} races={totals['races']} rows={totals['rows']} "
        f"held={totals['held']} manifest_sha256={manifest_sha256}"
    )


def _progress(phase: str, started: float, **values: int | str) -> None:
    details = "".join(f" {name}={value}" for name, value in values.items())
    typer.echo(f"phase={phase}{details} seconds={perf_counter() - started:.3f}", err=True)
