"""Define the ``combination_odds_yearly_predictions`` format: predicted odds, never a result.

One row per race with eight runners or more, ordered by race identifier. The lists hold the
predicted final odds before the payout ratio, in the order of
``make_features.asof_history.combinations``. The folds hold each purchase year's payout
ratios and trio market weights, so the expected payout and the blended probabilities follow
from this format and the stage predictions it names. This module converts and checks; the
CLI reads and writes.

The payout ratio of purchase year ``Y`` compares what the winners of ``Y - 1`` paid with
their prediction. It is needed to predict, but it also says how well that year was
predicted, so nothing prints it (ADR-064).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, cast

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from models.dataset.combination_arrays import POOLS, Pool, combination_count
from models.dataset.stage_arrays import MINIMUM_STAGE_RUNNERS, Float32Array, IntArray
from models.market.payout_ratio import PayoutRatio
from models.probability.trio_market_blend import TrioMarketBlend

FORMAT: Final = "combination_odds_yearly_predictions"
FORMAT_VERSION: Final = 1
PREDICTIONS_FILE: Final = "predictions.parquet"
DELAYED_FILE: Final = "delayed_predictions.parquet"
PREDICTION_SCHEMA: Final = pa.schema(
    [
        pa.field("test_year", pa.int16(), nullable=False),
        pa.field("race_id", pa.string(), nullable=False),
        pa.field("horse_numbers", pa.list_(pa.int16()), nullable=False),
        *(pa.field(f"{pool}_odds", pa.list_(pa.float32()), nullable=False) for pool in POOLS),
    ]
)
_MANIFEST_KEYS = frozenset(
    {"format", "format_version", "inputs", "config", "folds", "files", "provenance"}
)
_INPUT_KEYS = frozenset({"stage_predictions", "datamart", "delayed_datamart"})
_FOLD_KEYS = frozenset(
    {
        "purchase_year",
        "predicted_races",
        "market_exponents",
        "pools",
        "trio_blend",
        "races_with_late_labels",
        "last_label_usable_after",
    }
)
_POOL_KEYS = frozenset({"iterations", "train_rows", "early_stopping_rows", "payout_ratio"})
_RATIO_KEYS = frozenset({"edges", "ratios", "hits"})
_BLEND_KEYS = frozenset({"model", "market", "races", "first_year"})


@dataclass(frozen=True)
class CombinationOddsPredictions:
    """Hold validated predictions, one entry per race."""

    race_ids: tuple[str, ...]
    years: IntArray
    horse_numbers: tuple[IntArray, ...]
    odds: Mapping[Pool, tuple[Float32Array, ...]]


@dataclass(frozen=True)
class OddsFold:
    """Hold the constants that finish the predictions of one purchase year.

    ``trio_blend`` is None in the first year, which has no earlier predicted trio market.
    """

    market_exponents: tuple[float, float]
    payout_ratios: Mapping[Pool, PayoutRatio]
    trio_blend: TrioMarketBlend | None


def prediction_table(
    years: Sequence[int],
    race_ids: Sequence[str],
    horse_numbers: Sequence[IntArray],
    odds: Mapping[Pool, Sequence[Float32Array]],
) -> pa.Table:
    """Return the rows of some races in ``PREDICTION_SCHEMA``."""
    return pa.Table.from_arrays(
        [
            pa.array(list(years), pa.int16()),
            pa.array(list(race_ids), pa.string()),
            _lists([numbers.astype(np.int16) for numbers in horse_numbers], pa.int16()),
            *(_lists(odds[pool], pa.float32()) for pool in POOLS),
        ],
        schema=PREDICTION_SCHEMA,
    )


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


def check_manifest(manifest: object) -> tuple[dict[str, object], dict[int, OddsFold]]:
    """Return a parsed manifest and its folds by purchase year after checking both."""
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
        raise ValueError("combination odds manifest has missing or unsupported keys")
    if manifest["format"] != FORMAT or manifest["format_version"] != FORMAT_VERSION:
        raise ValueError("unsupported combination odds format")
    inputs, files = manifest["inputs"], manifest["files"]
    if not isinstance(inputs, dict) or set(inputs) != _INPUT_KEYS:
        raise ValueError("combination odds manifest must name its inputs")
    if not isinstance(files, dict) or not {PREDICTIONS_FILE} <= set(files) <= {
        PREDICTIONS_FILE,
        DELAYED_FILE,
    }:
        raise ValueError("combination odds manifest names unsupported files")
    if (inputs["delayed_datamart"] is not None) != (DELAYED_FILE in files):
        raise ValueError("the delayed predictions do not match the delayed datamart")
    folds: dict[int, OddsFold] = {}
    for fold in manifest["folds"]:
        if not isinstance(fold, dict) or set(fold) != _FOLD_KEYS:
            raise ValueError("combination odds manifest has missing or unsupported fold keys")
        folds[cast(int, fold["purchase_year"])] = _fold(fold, first=not folds)
    years = [cast(int, fold["purchase_year"]) for fold in manifest["folds"]]
    if not years or years != list(range(years[0], years[-1] + 1)):
        raise ValueError("combination odds folds must be consecutive years")
    return manifest, folds


def predictions_from_table(table: pa.Table, years: Sequence[int]) -> CombinationOddsPredictions:
    """Validate one predictions table against its purchase years and return it as arrays.

    Raises:
        ValueError: If the schema, order, years, runners or odds are wrong.
    """
    if not table.schema.equals(PREDICTION_SCHEMA):
        raise ValueError("combination odds do not follow the format")
    if any(table[name].null_count for name in PREDICTION_SCHEMA.names):
        raise ValueError("combination odds miss a required value")
    race_ids = cast(list[str], table["race_id"].to_pylist())
    if not race_ids or race_ids != sorted(set(race_ids)):
        raise ValueError("combination odds must be unique and ordered by race")
    row_years = table["test_year"].to_numpy().astype(np.int64)
    if row_years.tolist() != [int(name[:4]) for name in race_ids]:
        raise ValueError("a combination odds row belongs to another year")
    if set(row_years.tolist()) != set(years):
        raise ValueError("combination odds do not cover the years of their folds")
    numbers = [part.astype(np.int64) for part in _split(table["horse_numbers"])]
    if any(len(part) < MINIMUM_STAGE_RUNNERS or np.any(np.diff(part) <= 0) for part in numbers):
        raise ValueError("combination odds need eight runners or more, in number order")
    odds: dict[Pool, tuple[Float32Array, ...]] = {}
    for pool in POOLS:
        lists = _split(table[f"{pool}_odds"])
        expected = [combination_count(pool, len(part)) for part in numbers]
        if [len(part) for part in lists] != expected:
            raise ValueError(f"{pool} odds must hold one value per combination")
        if not all(np.all(np.isfinite(part) & (part > 0)) for part in lists):
            raise ValueError(f"predicted {pool} odds must be positive and finite")
        odds[pool] = tuple(cast(Float32Array, part.astype(np.float32)) for part in lists)
    return CombinationOddsPredictions(tuple(race_ids), row_years, tuple(numbers), odds)


def _fold(fold: Mapping[str, object], *, first: bool) -> OddsFold:
    pools, blend = fold["pools"], fold["trio_blend"]
    if not isinstance(pools, dict) or set(pools) != set(POOLS):
        raise ValueError("a combination odds fold must describe every pool")
    ratios: dict[Pool, PayoutRatio] = {}
    for pool in POOLS:
        entry = pools[pool]
        if not isinstance(entry, dict) or set(entry) != _POOL_KEYS:
            raise ValueError("a combination odds pool has missing or unsupported keys")
        ratio = entry["payout_ratio"]
        if not isinstance(ratio, dict) or set(ratio) != _RATIO_KEYS:
            raise ValueError("a payout ratio has missing or unsupported keys")
        ratios[pool] = PayoutRatio(
            tuple(ratio["edges"]), tuple(ratio["ratios"]), tuple(ratio["hits"])
        )
    if (blend is None) != first:
        raise ValueError("every purchase year but the first needs a trio blend")
    if blend is not None and (not isinstance(blend, dict) or set(blend) != _BLEND_KEYS):
        raise ValueError("a trio blend has missing or unsupported keys")
    second, third = cast(Sequence[float], fold["market_exponents"])
    return OddsFold(
        (float(second), float(third)),
        ratios,
        None if blend is None else TrioMarketBlend(blend["model"], blend["market"]),
    )


def _lists(values: Sequence[np.ndarray], kind: pa.DataType) -> pa.Array:
    ends = np.cumsum([0, *(len(part) for part in values)]).astype(np.int32)
    return pa.ListArray.from_arrays(pa.array(ends), pa.array(np.concatenate(values), kind))


def _split(column: pa.ChunkedArray) -> list[np.ndarray]:
    values = pc.list_flatten(column)
    if values.null_count:
        raise ValueError("combination odds miss a value")
    lengths = pc.list_value_length(column).to_numpy()
    return np.split(values.to_numpy(), np.cumsum(lengths)[:-1])


__all__ = [
    "DELAYED_FILE",
    "FORMAT",
    "FORMAT_VERSION",
    "PREDICTIONS_FILE",
    "PREDICTION_SCHEMA",
    "CombinationOddsPredictions",
    "OddsFold",
    "build_manifest",
    "check_manifest",
    "prediction_table",
    "predictions_from_table",
]
