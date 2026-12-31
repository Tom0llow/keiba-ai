"""Define the ``stage_yearly_predictions`` format: out-of-sample predictions, never a result.

One row per runner, ordered by race identifier and horse number. The ordered top-three
distribution follows from ``p_win``, ``second_scores`` and ``third_score``; PR 3 of #142
rebuilds it from here. This module converts and checks; the CLI reads and writes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, cast

import numpy as np
import pyarrow as pa

from models.dataset.stage_arrays import (
    Float32Array,
    FloatArray,
    IntArray,
    PlaceOutputs,
    StageInputs,
    WinnerOutputs,
    offsets_of_sizes,
    rows_of_races,
)

FORMAT: Final = "stage_yearly_predictions"
FORMAT_VERSION: Final = 1
PREDICTIONS_FILE: Final = "predictions.parquet"
DELAYED_FILE: Final = "delayed_predictions.parquet"
PREDICTION_SCHEMA: Final = pa.schema(
    [
        pa.field("test_year", pa.int16(), nullable=False),
        pa.field("race_id", pa.string(), nullable=False),
        pa.field("horse_id", pa.string(), nullable=False),
        pa.field("horse_number", pa.int16(), nullable=False),
        pa.field("log_market_share", pa.float64(), nullable=False),
        pa.field("log_win", pa.float64(), nullable=False),
        pa.field("predicted_final_win_odds", pa.float64(), nullable=False),
        # The last three are null before the first year with place models.
        pa.field("p_win", pa.float64()),
        pa.field("third_score", pa.float64()),
        # This horse wins: the score of each runner of the race as the second, null for itself.
        pa.field("second_scores", pa.list_(pa.float32())),
    ]
)
_PLACE_COLUMNS = ("p_win", "third_score", "second_scores")
_MANIFEST_KEYS = frozenset(
    {"format", "format_version", "inputs", "config", "folds", "files", "provenance"}
)
_DATAMART_KEYS = frozenset(
    {
        "manifest_sha256",
        "snapshot_id",
        "rules_sha256",
        "fitted_sha256",
        "held_races",
        "quote_cutoff_minutes",
    }
)
_FOLD_KEYS = frozenset(
    {
        "purchase_year",
        "predicted_races",
        "first_freeze_at",
        "winner",
        "final_win_odds",
        "stages",
    }
)
_STAGE_KEYS = frozenset(
    {
        "win_blend",
        "second_exponent",
        "third_exponent",
        "market_second_exponent",
        "market_third_exponent",
        "second_iterations",
        "third_iterations",
        "train_races",
        "early_stopping_races",
        "races_with_late_labels",
        "last_label_usable_after",
    }
)
_SUM_TOLERANCE = 1e-9


@dataclass(frozen=True)
class StagePredictions:
    """Hold validated predictions as race-grouped arrays.

    Races of a year without place models have NaN in ``win`` and ``third_scores`` and None
    in ``second_scores``.
    """

    race_ids: tuple[str, ...]
    years: IntArray
    offsets: IntArray
    horse_ids: tuple[str, ...]
    horse_numbers: IntArray
    log_market_share: FloatArray
    log_win: FloatArray
    final_win_odds: FloatArray
    win: FloatArray
    third_scores: FloatArray
    second_scores: tuple[Float32Array | None, ...]


def prediction_table(
    inputs: StageInputs, races: IntArray, winner: WinnerOutputs, places: PlaceOutputs | None
) -> pa.Table:
    """Return the rows of one purchase year's races in ``PREDICTION_SCHEMA``."""
    rows = rows_of_races(inputs.offsets, races)
    sizes = inputs.sizes[races]
    columns: list[pa.Array] = [
        pa.array(np.repeat(inputs.years[races], sizes).astype(np.int16)),
        pa.array(np.repeat(np.asarray(inputs.race_ids)[races], sizes).tolist(), pa.string()),
        pa.array([inputs.horse_ids[row] for row in rows.tolist()], pa.string()),
        pa.array(inputs.horse_numbers[rows].astype(np.int16)),
        pa.array(winner.log_market_share),
        pa.array(winner.log_win),
        pa.array(winner.final_win_odds),
    ]
    if places is None:
        columns.extend(pa.nulls(len(rows), PREDICTION_SCHEMA.field(n).type) for n in _PLACE_COLUMNS)
    else:
        flat = np.concatenate([matrix.reshape(-1) for matrix in places.second_scores])
        ends = offsets_of_sizes(np.repeat(sizes, sizes)).astype(np.int32)
        columns.extend(
            (
                pa.array(places.win),
                pa.array(places.third_scores),
                pa.ListArray.from_arrays(pa.array(ends), pa.array(flat, mask=np.isnan(flat))),
            )
        )
    return pa.Table.from_arrays(columns, schema=PREDICTION_SCHEMA)


def build_manifest(
    *,
    inputs: Mapping[str, object],
    config: Mapping[str, object],
    folds: Sequence[Mapping[str, object]],
    files: Mapping[str, Mapping[str, object]],
    provenance: Mapping[str, object],
) -> dict[str, object]:
    """Return the manifest; ``files`` holds the SHA-256 and row count of each table."""
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "inputs": dict(inputs),
        "config": dict(config),
        "folds": [dict(fold) for fold in folds],
        "files": {name: dict(entry) for name, entry in files.items()},
        "provenance": dict(provenance),
    }


def check_manifest(manifest: object) -> dict[str, object]:
    """Return a parsed manifest after checking its keys, version, inputs, files and folds."""
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
        raise ValueError("stage predictions manifest has missing or unsupported keys")
    if manifest["format"] != FORMAT or manifest["format_version"] != FORMAT_VERSION:
        raise ValueError("unsupported stage predictions format")
    files = manifest["files"]
    if not isinstance(files, dict) or not {PREDICTIONS_FILE} <= set(files) <= {
        PREDICTIONS_FILE,
        DELAYED_FILE,
    }:
        raise ValueError("stage predictions manifest names unsupported files")
    inputs = manifest["inputs"]
    if not isinstance(inputs, dict) or set(inputs) != {"datamart", "delayed_datamart"}:
        raise ValueError("stage predictions manifest must name both datamarts")
    if (inputs["delayed_datamart"] is not None) != (DELAYED_FILE in files):
        raise ValueError("the delayed predictions do not match the delayed datamart")
    for source in inputs.values():
        if source is not None and (not isinstance(source, dict) or set(source) != _DATAMART_KEYS):
            raise ValueError("stage predictions manifest has missing or unsupported input keys")
    for fold in manifest["folds"]:
        stages = fold["stages"] if isinstance(fold, dict) and set(fold) == _FOLD_KEYS else {}
        if stages is not None and set(stages) != _STAGE_KEYS:
            raise ValueError("stage predictions manifest has missing or unsupported fold keys")
    years = [cast(int, fold["purchase_year"]) for fold in manifest["folds"]]
    if not years or years != list(range(years[0], years[-1] + 1)):
        raise ValueError("stage predictions folds must be consecutive years")
    return manifest


def predictions_from_table(
    table: pa.Table, folds: Sequence[Mapping[str, object]]
) -> StagePredictions:
    """Validate one predictions table against its folds and return it as arrays.

    Raises:
        ValueError: If the schema, order, years, normalisation or place columns are wrong.
    """
    if not table.schema.equals(PREDICTION_SCHEMA):
        raise ValueError("stage predictions do not follow the format")
    if any(table[field.name].null_count for field in PREDICTION_SCHEMA if not field.nullable):
        raise ValueError("stage predictions miss a required value")
    race = np.asarray(table["race_id"].to_pylist(), dtype=np.str_)
    number = table["horse_number"].to_numpy().astype(np.int64)
    same = race[1:] == race[:-1]
    if not len(race) or np.any(race[1:] < race[:-1]) or np.any(same & (np.diff(number) <= 0)):
        raise ValueError("stage predictions must be ordered by race and horse number")
    starts = np.flatnonzero(np.concatenate(([True], ~same)))
    offsets = np.append(starts, len(race)).astype(np.int64)
    race_ids = tuple(race[starts].tolist())
    row_years = table["test_year"].to_numpy().astype(np.int64)
    if not np.array_equal(row_years, np.array([int(name[:4]) for name in race.tolist()])):
        raise ValueError("a stage prediction belongs to another year")
    years = row_years[starts]
    placed = {cast(int, fold["purchase_year"]): fold["stages"] is not None for fold in folds}
    if set(years.tolist()) != set(placed):
        raise ValueError("stage predictions do not cover the years of their folds")
    has_places = np.array([placed[year] for year in years.tolist()])
    rows_with_places = np.repeat(has_places, np.diff(offsets))
    for name in _PLACE_COLUMNS:
        valid = table[name].is_valid().to_numpy()
        if not np.array_equal(valid, rows_with_places):
            raise ValueError(f"stage predictions have {name} in the wrong years")
    result = StagePredictions(
        race_ids=race_ids,
        years=years,
        offsets=offsets,
        horse_ids=tuple(cast(list[str], table["horse_id"].to_pylist())),
        horse_numbers=number,
        log_market_share=table["log_market_share"].to_numpy(),
        log_win=table["log_win"].to_numpy(),
        final_win_odds=table["predicted_final_win_odds"].to_numpy(),
        win=table["p_win"].to_numpy(zero_copy_only=False),
        third_scores=table["third_score"].to_numpy(zero_copy_only=False),
        second_scores=_second_scores(table["second_scores"], offsets, has_places),
    )
    _check_values(result, rows_with_places)
    return result


def market_exponents(folds: Sequence[Mapping[str, object]]) -> dict[int, tuple[float, float]]:
    """Return the powers that shrink the win market for second and third place, by year.

    The years before the first place models take its exponents, which were fitted on them.

    Raises:
        ValueError: If no purchase year has place models.
    """
    known = {
        cast(int, fold["purchase_year"]): cast(Mapping[str, float], fold["stages"])
        for fold in folds
        if fold["stages"] is not None
    }
    if not known:
        raise ValueError("the stage predictions have no place models")
    first = min(known)
    result: dict[int, tuple[float, float]] = {}
    for fold in folds:
        year = cast(int, fold["purchase_year"])
        stages = known[max(year, first)]
        result[year] = (stages["market_second_exponent"], stages["market_third_exponent"])
    return result


def predictions_of_years(
    predictions: StagePredictions, first_year: int, last_year: int
) -> StagePredictions:
    """Return the races of consecutive years.

    Raises:
        ValueError: If a year of the range is not predicted.
    """
    wanted = set(range(first_year, last_year + 1))
    if not wanted or wanted - set(predictions.years.tolist()):
        raise ValueError(f"the stage predictions do not cover {first_year} to {last_year}")
    chosen = np.flatnonzero((predictions.years >= first_year) & (predictions.years <= last_year))
    races = slice(int(chosen[0]), int(chosen[-1]) + 1)
    first_row = int(predictions.offsets[races.start])
    rows = slice(first_row, int(predictions.offsets[races.stop]))
    return StagePredictions(
        race_ids=predictions.race_ids[races],
        years=predictions.years[races],
        offsets=predictions.offsets[races.start : races.stop + 1] - first_row,
        horse_ids=predictions.horse_ids[rows],
        horse_numbers=predictions.horse_numbers[rows],
        log_market_share=predictions.log_market_share[rows],
        log_win=predictions.log_win[rows],
        final_win_odds=predictions.final_win_odds[rows],
        win=predictions.win[rows],
        third_scores=predictions.third_scores[rows],
        second_scores=predictions.second_scores[races],
    )


def _second_scores(
    column: pa.ChunkedArray, offsets: IntArray, has_places: np.ndarray
) -> tuple[Float32Array | None, ...]:
    values = column.combine_chunks()
    if isinstance(values, pa.ChunkedArray):
        values = pa.concat_arrays(values.chunks)
    sizes = np.diff(offsets)
    lengths = values.value_lengths().fill_null(0).to_numpy(zero_copy_only=False)
    if not np.array_equal(lengths, np.repeat(np.where(has_places, sizes, 0), sizes)):
        raise ValueError("second_scores must hold one score for every runner")
    flat = values.flatten().to_numpy(zero_copy_only=False).astype(np.float32)
    result: list[Float32Array | None] = []
    position = 0
    for size, placed in zip(sizes.tolist(), has_places.tolist(), strict=True):
        if not placed:
            result.append(None)
            continue
        matrix = flat[position : position + size * size].reshape(size, size)
        position += size * size
        if not np.array_equal(np.isfinite(matrix), ~np.eye(size, dtype=np.bool_)):
            raise ValueError("second_scores must be missing for the winner itself only")
        result.append(matrix)
    return tuple(result)


def _check_values(predictions: StagePredictions, rows_with_places: np.ndarray) -> None:
    starts = predictions.offsets[:-1]
    for values in (predictions.log_market_share, predictions.log_win):
        if not np.all(np.isfinite(values)):
            raise ValueError("stage predictions hold a value that is not finite")
    odds = predictions.final_win_odds
    if not np.all(np.isfinite(odds) & (odds > 0)):
        raise ValueError("predicted final win odds must be positive and finite")
    for values in (predictions.win, predictions.third_scores):
        if not np.all(np.isfinite(values[rows_with_places])):
            raise ValueError("stage predictions hold a value that is not finite")
    totals = np.add.reduceat(np.exp(predictions.log_win), starts)
    win = np.where(rows_with_places, predictions.win, 0.0)
    win_totals = np.add.reduceat(win, starts)
    expected = np.logical_or.reduceat(rows_with_places, starts).astype(np.float64)
    if (
        np.any(np.abs(totals - 1) > _SUM_TOLERANCE)
        or np.any(np.abs(win_totals - expected) > _SUM_TOLERANCE)
        or np.any(win < 0)
    ):
        raise ValueError("win probabilities must sum to one in every race")


__all__ = [
    "DELAYED_FILE",
    "FORMAT",
    "FORMAT_VERSION",
    "PREDICTIONS_FILE",
    "PREDICTION_SCHEMA",
    "StagePredictions",
    "build_manifest",
    "check_manifest",
    "market_exponents",
    "prediction_table",
    "predictions_from_table",
    "predictions_of_years",
]
