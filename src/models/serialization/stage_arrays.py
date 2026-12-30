"""Convert as-of datamart tables into the stage models' arrays, ordered by race identifier."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import cast

import numpy as np
import pyarrow as pa

from models.dataset.stage_arrays import (
    BoolArray,
    Float32Array,
    IntArray,
    StageInputs,
    StageLabels,
    offsets_of_sizes,
    rows_of_races,
)


def stage_inputs_from_tables(
    rows: pa.Table, races: pa.Table, *, feature_columns: Sequence[str]
) -> StageInputs:
    """Return the features of validated ``asof_history_datamart`` tables.

    Rows must be the runners of ``races``, race by race, as the datamart reader returns
    them. Columns are copied one at a time, so a full period is never held as float64.
    """
    race_ids, sizes, order = _race_order(races)
    names = tuple(feature_columns)
    chosen = _ordered_rows(rows, race_ids, sizes, order)
    features: Float32Array = np.empty((len(chosen), len(names)), dtype=np.float32)
    for position, name in enumerate(names):
        features[:, position] = rows[name].to_numpy()[chosen]
    freeze = cast(list[datetime], races["freeze_at"].to_pylist())
    ordered = [race_ids[race] for race in order.tolist()]
    horses = cast(list[str], rows["horse_id"].take(pa.array(chosen)).to_pylist())
    return StageInputs(
        race_ids=tuple(ordered),
        years=np.array([int(name[:4]) for name in ordered], dtype=np.int64),
        freeze_at=tuple(freeze[race] for race in order.tolist()),
        offsets=offsets_of_sizes(sizes[order]),
        horse_ids=tuple(horses),
        horse_numbers=rows["horse_number"].to_numpy()[chosen].astype(np.int64),
        features=features,
        feature_names=names,
    )


def stage_labels_from_table(labels: pa.Table) -> tuple[StageLabels, tuple[str, ...]]:
    """Return the results of a validated label table, and the horse of every row."""
    race_ids, starts, offsets, chosen = _label_order(labels)
    usable = cast(list[datetime], labels["label_usable_after"].take(pa.array(starts)).to_pylist())
    finish = labels["finish_position"].fill_null(0).to_numpy()[chosen].astype(np.int64)
    result = StageLabels.from_results(
        race_ids,
        offsets,
        tuple(usable),
        finish,
        labels["final_win_odds"].to_numpy(zero_copy_only=False)[chosen].astype(np.float64),
    )
    horses = cast(list[str], labels["horse_id"].take(pa.array(chosen)).to_pylist())
    return result, tuple(horses)


def starters_from_table(labels: pa.Table) -> BoolArray:
    """Mark the runners that started, in the row order of ``stage_labels_from_table``.

    A ticket on a horse that did not start is refunded (ADR-064).
    """
    _, _, _, chosen = _label_order(labels)
    return np.asarray(labels["started"].to_numpy(zero_copy_only=False)[chosen], dtype=np.bool_)


def _label_order(labels: pa.Table) -> tuple[tuple[str, ...], IntArray, IntArray, IntArray]:
    """Return the races by identifier with their first source rows, offsets and all rows."""
    identities = np.asarray(labels["race_id"].to_pylist(), dtype=np.str_)
    starts = np.flatnonzero(np.concatenate(([True], identities[1:] != identities[:-1])))
    race_ids = identities[starts].tolist()
    if len(set(race_ids)) != len(race_ids):
        raise ValueError("label rows must be contiguous by race")
    offsets = np.append(starts, len(identities)).astype(np.int64)
    order = np.argsort(np.asarray(race_ids, dtype=np.str_), kind="stable")
    return (
        tuple(race_ids[race] for race in order.tolist()),
        starts[order],
        offsets_of_sizes(np.diff(offsets)[order]),
        rows_of_races(offsets, order),
    )


def _race_order(races: pa.Table) -> tuple[list[str], IntArray, IntArray]:
    race_ids = cast(list[str], races["race_id"].to_pylist())
    sizes = races["runner_count"].to_numpy().astype(np.int64)
    order = np.argsort(np.asarray(race_ids, dtype=np.str_), kind="stable")
    return race_ids, sizes, order


def _ordered_rows(
    rows: pa.Table, race_ids: list[str], sizes: IntArray, order: IntArray
) -> IntArray:
    expected = np.repeat(np.asarray(race_ids, dtype=np.str_), sizes)
    if not np.array_equal(np.asarray(rows["race_id"].to_pylist(), dtype=np.str_), expected):
        raise ValueError("stage rows do not match their races")
    return rows_of_races(offsets_of_sizes(sizes), order)


__all__ = ["stage_inputs_from_tables", "stage_labels_from_table", "starters_from_table"]
