"""Tests for the saved stage prediction format."""

from collections.abc import Callable
from typing import cast

import numpy as np
import pyarrow as pa
import pytest

from models.dataset.stage_arrays import PlaceOutputs, WinnerOutputs, rows_of_races
from models.probability.conditional_logit import race_softmax
from models.serialization.stage_predictions import (
    DELAYED_FILE,
    PREDICTION_SCHEMA,
    PREDICTIONS_FILE,
    build_manifest,
    check_manifest,
    market_exponents,
    prediction_table,
    predictions_from_table,
    predictions_of_years,
)
from tests.stage_fixtures import stage_world

WORLD = stage_world([2013, 2014], races_per_year=4)
FOLDS: list[dict[str, object]] = [
    {"purchase_year": 2013, "stages": None},
    {"purchase_year": 2014, "stages": {}},
]


def _outputs(races: np.ndarray) -> tuple[WinnerOutputs, PlaceOutputs]:
    """Return arbitrary predictions; every ordered pair of a race has its own second score."""
    rows = rows_of_races(WORLD.inputs.offsets, races)
    sizes = WORLD.inputs.sizes[races]
    offsets = np.concatenate(([0], np.cumsum(sizes)))
    rng = np.random.default_rng(1)
    win = race_softmax(rng.normal(size=len(rows)), offsets)
    second: list[np.ndarray] = []
    for size in sizes.tolist():
        matrix = np.arange(size * size, dtype=np.float32).reshape(size, size) / 8
        np.fill_diagonal(matrix, np.nan)
        second.append(matrix)
    share = WORLD.inputs.column("m5_lq")[rows]
    return (
        WinnerOutputs(share, np.log(win), rng.uniform(1.5, 80, len(rows))),
        PlaceOutputs(win, rng.normal(size=len(rows)), tuple(second)),
    )


def _table() -> pa.Table:
    early, late = np.arange(4), np.arange(4, 8)
    return pa.concat_tables(
        [
            prediction_table(WORLD.inputs, early, _outputs(early)[0], None),
            prediction_table(WORLD.inputs, late, *_outputs(late)),
        ]
    ).combine_chunks()


def test_predictions_survive_a_round_trip() -> None:
    late = np.arange(4, 8)
    winner, places = _outputs(late)
    read = predictions_from_table(_table(), FOLDS)

    first = int(WORLD.inputs.offsets[4])
    assert read.race_ids == WORLD.inputs.race_ids
    assert read.horse_ids == WORLD.inputs.horse_ids
    np.testing.assert_array_equal(read.offsets, WORLD.inputs.offsets)
    np.testing.assert_array_equal(read.log_win[first:], winner.log_win)
    np.testing.assert_array_equal(read.final_win_odds[first:], winner.final_win_odds)
    np.testing.assert_array_equal(read.win[first:], places.win)
    np.testing.assert_array_equal(read.third_scores[first:], places.third_scores)
    assert np.isnan(read.win[:first]).all()
    assert read.second_scores[:4] == (None,) * 4
    for saved, expected in zip(read.second_scores[4:], places.second_scores, strict=True):
        np.testing.assert_array_equal(saved, expected)
    # Row 0 is the race that horse 0 wins; a transposed matrix would hold another value here.
    first_race = cast(np.ndarray, read.second_scores[4])
    assert first_race[0, 1] == 1 / 8
    assert first_race[1, 0] == len(first_race) / 8


def test_years_can_be_taken_out_of_the_predictions() -> None:
    whole = predictions_from_table(_table(), FOLDS)
    late = predictions_of_years(whole, 2014, 2014)
    first_row = int(whole.offsets[4])

    assert late.race_ids == whole.race_ids[4:]
    assert late.offsets.tolist() == (whole.offsets[4:] - first_row).tolist()
    assert late.horse_ids == whole.horse_ids[first_row:]
    for name in ("horse_numbers", "log_market_share", "log_win", "final_win_odds", "win"):
        np.testing.assert_array_equal(getattr(late, name), getattr(whole, name)[first_row:])
    np.testing.assert_array_equal(late.third_scores, whole.third_scores[first_row:])
    assert late.second_scores[1] is whole.second_scores[5]
    assert predictions_of_years(whole, 2013, 2014).race_ids == whole.race_ids
    for years in ((2014, 2015), (2014, 2013)):
        with pytest.raises(ValueError, match="do not cover"):
            predictions_of_years(whole, *years)


def test_years_without_place_models_borrow_the_first_market_exponents() -> None:
    def fold(year: int, exponents: tuple[float, float] | None) -> dict[str, object]:
        stages = exponents and {
            "market_second_exponent": exponents[0],
            "market_third_exponent": exponents[1],
        }
        return {"purchase_year": year, "stages": stages}

    folds = [fold(2012, None), fold(2013, None), fold(2014, (0.9, 0.8)), fold(2015, (0.7, 0.6))]
    assert market_exponents(folds) == {
        2012: (0.9, 0.8),
        2013: (0.9, 0.8),
        2014: (0.9, 0.8),
        2015: (0.7, 0.6),
    }
    with pytest.raises(ValueError, match="no place models"):
        market_exponents(folds[:2])


def test_no_column_holds_a_result() -> None:
    assert PREDICTION_SCHEMA.names == [
        "test_year",
        "race_id",
        "horse_id",
        "horse_number",
        "log_market_share",
        "log_win",
        "predicted_final_win_odds",
        "p_win",
        "third_score",
        "second_scores",
    ]


def _with(name: str, change: Callable[[list[object]], list[object]]) -> pa.Table:
    table = _table()
    field = table.schema.field(name)
    values = pa.array(change(table[name].to_pylist()), field.type)
    return table.set_column(table.schema.get_field_index(name), field, values)


def _last(value: object) -> Callable[[list[object]], list[object]]:
    return lambda values: [*values[:-1], value]


def _last_scores(change: Callable[[list[object]], list[object]]) -> pa.Table:
    return _with(
        "second_scores", lambda values: [*values[:-1], change(cast(list[object], values[-1]))]
    )


@pytest.mark.parametrize(
    ("table", "message"),
    [
        (lambda: _table().drop_columns(["p_win"]), "do not follow the format"),
        (lambda: _table().take(pa.array(range(_table().num_rows))[::-1]), "ordered by race"),
        (lambda: _with("horse_number", _last(1)), "ordered by race"),
        (lambda: _with("test_year", _last(2013)), "belongs to another year"),
        (lambda: _table().slice(0, int(WORLD.inputs.offsets[4])), "do not cover the years"),
        (lambda: _with("p_win", _last(None)), "p_win in the wrong years"),
        (lambda: _with("third_score", lambda v: [0.0, *v[1:]]), "third_score in the wrong years"),
        (lambda: _with("log_win", _last(float("nan"))), "not finite"),
        (lambda: _with("log_win", _last(0.0)), "must sum to one"),
        (lambda: _with("p_win", _last(0.9)), "must sum to one"),
        (lambda: _with("p_win", _last(float("nan"))), "not finite"),
        (lambda: _with("third_score", _last(float("inf"))), "not finite"),
        (lambda: _with("predicted_final_win_odds", _last(0.0)), "must be positive"),
        (lambda: _last_scores(lambda v: v[:-1]), "one score for every runner"),
        (lambda: _last_scores(lambda v: [None, *v[1:]]), "missing for the winner itself only"),
        (lambda: _last_scores(lambda v: [*v[:-1], 1.0]), "missing for the winner itself only"),
    ],
)
def test_malformed_predictions_are_rejected(table: Callable[[], pa.Table], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        predictions_from_table(table(), FOLDS)


SOURCE = {
    "manifest_sha256": "0" * 64,
    "snapshot_id": "one",
    "rules_sha256": "0" * 64,
    "fitted_sha256": {},
    "held_races": 0,
    "quote_cutoff_minutes": 5,
}
STAGES = {
    "win_blend": [1.0, 0.0, 0.0],
    "second_exponent": 0.8,
    "third_exponent": 0.7,
    "market_second_exponent": 0.9,
    "market_third_exponent": 0.6,
    "second_iterations": 1,
    "third_iterations": 1,
    "train_races": 1,
    "early_stopping_races": 1,
    "races_with_late_labels": 0,
    "last_label_usable_after": "2013-01-05T00:00:00+00:00",
}


def _fold(year: int, stages: object) -> dict[str, object]:
    return {
        "purchase_year": year,
        "predicted_races": 1,
        "first_freeze_at": "2014-01-05T00:00:00+00:00",
        "winner": {},
        "final_win_odds": {},
        "stages": stages,
    }


def _manifest() -> dict[str, object]:
    return build_manifest(
        inputs={"datamart": SOURCE, "delayed_datamart": SOURCE},
        config={},
        folds=[_fold(2013, None), _fold(2014, STAGES)],
        files={PREDICTIONS_FILE: {}, DELAYED_FILE: {}},
        provenance={},
    )


def test_a_built_manifest_passes_its_own_check() -> None:
    manifest = _manifest()
    assert check_manifest(manifest) is manifest


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"extra": 1}, "unsupported keys"),
        ({"format_version": 2}, "unsupported stage predictions format"),
        ({"files": {DELAYED_FILE: {}}}, "unsupported files"),
        ({"files": {PREDICTIONS_FILE: {}, "other": {}}}, "unsupported files"),
        ({"folds": [_fold(2014, STAGES), _fold(2013, None)]}, "consecutive years"),
        ({"folds": [{"purchase_year": 2013, "stages": None}]}, "unsupported fold keys"),
        ({"folds": [_fold(2014, {})]}, "unsupported fold keys"),
        ({"folds": [_fold(2014, {**STAGES, "loss": 1.0})]}, "unsupported fold keys"),
        ({"inputs": {}}, "name both datamarts"),
        ({"inputs": {"datamart": SOURCE, "delayed_datamart": None}}, "do not match the delayed"),
        ({"inputs": {"datamart": {}, "delayed_datamart": SOURCE}}, "unsupported input keys"),
        ({"inputs": {"datamart": SOURCE, "delayed_datamart": {}}}, "unsupported input keys"),
        ({"folds": []}, "consecutive years"),
    ],
)
def test_other_manifests_are_rejected(change: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        check_manifest({**_manifest(), **change})
