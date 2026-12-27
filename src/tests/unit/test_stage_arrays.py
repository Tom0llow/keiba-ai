"""Tests for the stage models' arrays and the reasons that exclude a race."""

from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pyarrow as pa
import pytest

from models.dataset.stage_arrays import (
    StageInputs,
    StageLabels,
    offsets_of_sizes,
    rows_of_races,
)
from models.serialization.stage_arrays import stage_inputs_from_tables, stage_labels_from_table
from tests.stage_fixtures import stage_world

NOON = datetime(2014, 1, 5, 3, 0, tzinfo=UTC)


def _tables() -> tuple[pa.Table, pa.Table, pa.Table]:
    """Return three races in freeze order, which is not the order of their identifiers."""
    names = ["2014010506010101", "2014010508010101", "2014010506010102"]
    sizes = [3, 5, 4]
    race = [name for name, size in zip(names, sizes, strict=True) for _ in range(size)]
    numbers = [1, 2, 3, 1, 3, 4, 5, 8, 2, 4, 6, 7]
    rows = pa.table(
        {
            "race_id": race,
            "horse_id": [
                f"{name[-6:]}-{number}" for name, number in zip(race, numbers, strict=True)
            ],
            "horse_number": pa.array(numbers, pa.int16()),
            "a": pa.array([None if n == 4 else float(n) for n in numbers], pa.float32()),
            "b": pa.array([float(index) for index in range(12)], pa.float32()),
        }
    )
    races = pa.table(
        {
            "race_id": names,
            "freeze_at": [NOON + timedelta(minutes=index) for index in range(3)],
            "runner_count": pa.array(sizes, pa.int16()),
        }
    )
    labels = rows.select(["race_id", "horse_id"]).append_column(
        "finish_position", pa.array([1, 2, 3, 2, 1, 3, 4, None, 1, 2, 3, 4], pa.int16())
    )
    labels = labels.append_column("final_win_odds", pa.array([2.0 + n for n in range(12)]))
    usable = [NOON + timedelta(days=8, minutes=names.index(name)) for name in race]
    return rows, races, labels.append_column("label_usable_after", pa.array(usable))


def test_tables_are_ordered_by_race_and_keep_every_row_together() -> None:
    rows, races, labels = _tables()
    inputs = stage_inputs_from_tables(rows, races, feature_columns=["b", "a"])
    results, horses = stage_labels_from_table(labels)

    assert inputs.race_ids == ("2014010506010101", "2014010506010102", "2014010508010101")
    assert inputs.offsets.tolist() == results.offsets.tolist() == [0, 3, 7, 12]
    assert inputs.horse_numbers.tolist() == [1, 2, 3, 2, 4, 6, 7, 1, 3, 4, 5, 8]
    assert inputs.features.dtype == np.float32
    np.testing.assert_array_equal(inputs.column("b"), [0, 1, 2, 8, 9, 10, 11, 3, 4, 5, 6, 7])
    np.testing.assert_array_equal(np.isnan(inputs.column("a")), inputs.horse_numbers == 4)
    assert [moment.minute for moment in inputs.freeze_at] == [0, 2, 1]
    assert horses == inputs.horse_ids
    assert results.race_ids == inputs.race_ids
    assert results.finish_positions.tolist() == [1, 2, 3, 1, 2, 3, 4, 2, 1, 3, 4, 0]
    np.testing.assert_array_equal(results.final_win_odds, [2, 3, 4, 10, 11, 12, 13, 5, 6, 7, 8, 9])
    assert [moment.minute for moment in results.label_usable_after] == [0, 2, 1]


def test_inputs_have_no_field_for_a_result() -> None:
    names = {field.name for field in fields(StageInputs)}
    assert not {name for name in names if "finish" in name or "final" in name or "label" in name}


def test_rows_that_do_not_match_their_races_are_rejected() -> None:
    rows, races, labels = _tables()
    with pytest.raises(ValueError, match="do not match their races"):
        stage_inputs_from_tables(rows.slice(1), races, feature_columns=["a"])
    mixed = labels.take(pa.array([0, 3, 1, 2, *range(4, 12)]))
    with pytest.raises(ValueError, match="contiguous by race"):
        stage_labels_from_table(mixed)


@pytest.mark.parametrize(
    ("finish", "odds", "reason"),
    [
        ([1, 2, 3, 4, 5, 6, 7, 8], [5.0] * 8, None),
        # A horse without a position does not matter below the first three.
        ([1, 2, 3, 0, 5, 6, 7, 8], [5.0] * 8, None),
        ([1, 1, 3, 4, 5, 6, 7, 8], [5.0] * 8, "tied_first"),
        ([1, 2, 3, 4, 5, 6, 7, 0], [5.0] * 7 + [np.nan], "missing_final_odds"),
        ([1, 1, 3, 4, 5, 6, 7, 0], [5.0] * 7 + [np.nan], "tied_first"),
        ([1, 2, 2, 4, 5, 6, 7, 8], [5.0] * 8, "tied_second_or_third"),
        ([1, 2, 3, 3, 5, 6, 7, 8], [5.0] * 8, "tied_second_or_third"),
        # The second or third horse had no quote, so its row is missing.
        ([1, 3, 4, 5, 6, 7, 8, 9], [5.0] * 8, "missing_second_or_third"),
        ([1, 2, 4, 5, 6, 7, 8, 9], [5.0] * 8, "missing_second_or_third"),
    ],
)
def test_races_without_a_clear_top_three_are_excluded_with_a_reason(
    finish: list[int], odds: list[float], reason: str | None
) -> None:
    labels = StageLabels.from_results(
        ("2014010506010101",),
        np.array([0, 8]),
        (NOON,),
        np.array(finish),
        np.array(odds),
    )
    assert labels.exclusions == (reason,)
    assert labels.winner_races.tolist() == [reason not in ("tied_first", "missing_final_odds")]
    assert labels.stage_races.tolist() == labels.place_races.tolist() == [reason is None]


def test_place_models_need_eight_runners() -> None:
    labels = StageLabels.from_results(
        ("2014010506010101", "2014010506010102"),
        np.array([0, 7, 15]),
        (NOON, NOON),
        np.array([*range(1, 8), *range(1, 9)]),
        np.full(15, 5.0),
    )
    assert labels.place_races.tolist() == [True, True]
    assert labels.stage_races.tolist() == [False, True]


def test_a_labeled_race_needs_a_winner() -> None:
    with pytest.raises(ValueError, match="needs a winner"):
        StageLabels.from_results(
            ("2014010506010101",), np.array([0, 3]), (NOON,), np.array([2, 3, 4]), np.ones(3)
        )


def test_rows_of_races_follow_the_requested_order() -> None:
    offsets = offsets_of_sizes(np.array([3, 4, 5]))
    assert rows_of_races(offsets, [2, 0]).tolist() == [7, 8, 9, 10, 11, 0, 1, 2]
    assert rows_of_races(offsets, []).tolist() == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda i: {"race_ids": i.race_ids[::-1]}, "ordered by identifier"),
        (lambda i: {"offsets": i.offsets + 1}, "cover every row"),
        (lambda i: {"horse_numbers": i.horse_numbers[::-1].copy()}, "ordered by horse number"),
        (lambda i: {"features": i.features.astype(np.float64)}, "float32 matrix"),
        (lambda i: {"feature_names": ("ug",) * 7}, "must be unique"),
    ],
)
def test_malformed_inputs_are_rejected(change: object, message: str) -> None:
    inputs = stage_world([2014], races_per_year=3).inputs
    with pytest.raises(ValueError, match=message):
        replace(inputs, **change(inputs))  # type: ignore[operator]
