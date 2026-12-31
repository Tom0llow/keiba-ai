"""Tests for the saved format of the combination odds."""

import copy
import json
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from models.dataset.combination_arrays import POOLS, combination_count
from models.market.payout_ratio import PayoutRatio
from models.probability.trio_market_blend import TrioMarketBlend
from models.serialization.combination_odds_predictions import (
    PREDICTION_SCHEMA,
    build_manifest,
    check_manifest,
    prediction_table,
    predictions_from_table,
)

RACES = ("2014010506010101", "2015010406010102")
NUMBERS = [np.array([1, 2, 3, 5, 6, 7, 8, 9]), np.arange(1, 10)]


def _table() -> pa.Table:
    return prediction_table(
        [2014, 2015],
        RACES,
        NUMBERS,
        {
            pool: [
                np.arange(1, combination_count(pool, len(numbers)) + 1, dtype=np.float32) + shift
                for shift, numbers in enumerate(NUMBERS)
            ]
            for pool in POOLS
        },
    )


def _fold(year: int, blend: Mapping[str, object] | None) -> dict[str, object]:
    pool = {
        "iterations": 3,
        "train_rows": 10,
        "early_stopping_rows": 5,
        "payout_ratio": {"edges": [1.0], "ratios": [0.9, 1.1], "hits": [4, 5]},
    }
    return {
        "purchase_year": year,
        "predicted_races": 1,
        "market_exponents": [0.9, 0.8],
        "pools": {name: copy.deepcopy(pool) for name in POOLS},
        "trio_blend": blend,
        "races_with_late_labels": 0,
        "last_label_usable_after": "2014-01-01T00:00:00+00:00",
    }


def _manifest() -> dict[str, object]:
    blend = {"model": 0.9, "market": 0.1, "races": 7, "first_year": 2014}
    manifest = build_manifest(
        inputs={"stage_predictions": {}, "datamart": {}, "delayed_datamart": None},
        config={},
        folds=[_fold(2014, None), _fold(2015, blend)],
        files={"predictions.parquet": {"sha256": "0", "rows": 2}},
        provenance={},
    )
    return dict(json.loads(json.dumps(manifest)))


def test_a_table_and_its_manifest_read_back_as_written() -> None:
    _, folds = check_manifest(_manifest())
    actual = predictions_from_table(_table(), sorted(folds))

    assert actual.race_ids == RACES
    assert actual.years.tolist() == [2014, 2015]
    assert [numbers.tolist() for numbers in actual.horse_numbers] == [n.tolist() for n in NUMBERS]
    assert [len(odds) for odds in actual.odds["trio"]] == [56, 84]
    assert actual.odds["wide"][1].dtype == np.float32
    np.testing.assert_array_equal(actual.odds["wide"][1], np.arange(36) + 2)
    assert folds[2014].trio_blend is None
    assert folds[2015].trio_blend == TrioMarketBlend(0.9, 0.1)
    assert folds[2015].market_exponents == (0.9, 0.8)
    assert folds[2015].payout_ratios["trio"] == PayoutRatio((1.0,), (0.9, 1.1), (4, 5))


def _pool(manifest: dict[str, Any]) -> Any:
    return manifest["folds"][1]["pools"]["wide"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda m: m.update(extra=1), "unsupported keys"),
        (lambda m: m.update(format_version=2), "unsupported combination odds format"),
        (lambda m: m["inputs"].pop("datamart"), "must name its inputs"),
        (lambda m: m["files"].update({"loss.json": {}}), "unsupported files"),
        (lambda m: m["inputs"].update(delayed_datamart={}), "do not match the delayed datamart"),
        (lambda m: m["folds"][0].update(loss=1.0), "unsupported fold keys"),
        (lambda m: m["folds"][1].update(purchase_year=2016), "consecutive years"),
        (lambda m: m.update(folds=[]), "consecutive years"),
        (lambda m: m["folds"][1]["pools"].pop("trio"), "every pool"),
        (lambda m: _pool(m).update(rmse=0.1), "pool has missing or unsupported keys"),
        (lambda m: _pool(m)["payout_ratio"].pop("hits"), "payout ratio has missing"),
        (lambda m: _pool(m)["payout_ratio"].update(ratios=[0.9, -1.0]), "must be positive"),
        (lambda m: m["folds"][1].update(trio_blend=None), "but the first needs a trio blend"),
        (lambda m: m["folds"][1]["trio_blend"].pop("races"), "trio blend has missing"),
    ],
)
def test_changed_manifests_are_rejected(
    change: Callable[[dict[str, object]], object], message: str
) -> None:
    manifest = _manifest()
    change(manifest)
    with pytest.raises(ValueError, match=message):
        check_manifest(manifest)


def _replaced(row: int, **values: object) -> pa.Table:
    rows = _table().to_pylist()
    rows[row].update(values)
    return pa.Table.from_pylist(rows, schema=PREDICTION_SCHEMA)


@pytest.mark.parametrize(
    ("table", "message"),
    [
        (_table().drop_columns(["test_year"]), "do not follow the format"),
        (_table().take(pa.array([1, 0])), "ordered by race"),
        (_table().take(pa.array([0, 0])), "ordered by race"),
        (_replaced(0, test_year=2015), "belongs to another year"),
        (_table().slice(0, 1), "do not cover the years"),
        (_replaced(0, horse_numbers=[1, 2, 3, 5, 7, 6, 8, 9]), "in number order"),
        (_replaced(0, horse_numbers=[1, 2, 3, 5, 6, 7, 8]), "eight runners or more"),
        (_replaced(1, trio_odds=[1.0] * 83), "trio odds must hold one value"),
        (_replaced(1, wide_odds=[1.0] * 35 + [0.0]), "wide odds must be positive"),
        (_replaced(1, quinella_odds=[1.0] * 35 + [None]), "miss a value"),
    ],
)
def test_changed_tables_are_rejected(table: pa.Table, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        predictions_from_table(table, [2014, 2015])
