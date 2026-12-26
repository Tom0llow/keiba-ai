"""Build small synthetic inputs and results for the stage models."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa

from data.loader.file_hash import file_sha256
from make_datamart.tables.asof import (
    LABEL_SCHEMA,
    RACE_SCHEMA,
    ROW_SCHEMA,
    AsofDatamartWriter,
    AsofYear,
)
from make_features.asof_history.contract import ASOF_COLUMNS, contract_metadata, contract_sha256
from models.dataset.stage_arrays import StageInputs, StageLabels, offsets_of_sizes

FEATURES = ("m5_lq", "m5_o", "early_rel", "ug", "kal_l3~", "signal", "noise")
ALL_FEATURES = tuple(column.name for column in ASOF_COLUMNS)


@dataclass(frozen=True)
class StageWorld:
    """Hold matching inputs and results; every label is usable eight days after its race."""

    inputs: StageInputs
    finish: np.ndarray
    final_odds: np.ndarray

    def labels(self, last_year: int | None = None) -> StageLabels:
        """Return the results of the races before ``last_year``, or of every race."""
        years = self.inputs.years
        count = len(years) if last_year is None else int(np.count_nonzero(years < last_year))
        offsets = self.inputs.offsets[: count + 1]
        rows = int(offsets[-1])
        return StageLabels.from_results(
            self.inputs.race_ids[:count],
            offsets,
            tuple(usable_after(name) for name in self.inputs.race_ids[:count]),
            self.finish[:rows].copy(),
            self.final_odds[:rows].copy(),
        )


def usable_after(race_id: str) -> datetime:
    """Return midnight (JST) eight days after the race day."""
    day = datetime.strptime(race_id[:8], "%Y%m%d").replace(tzinfo=UTC)
    return day + timedelta(days=8) - timedelta(hours=9)


def stage_world(
    years: Sequence[int],
    *,
    races_per_year: int = 60,
    sizes: Sequence[int] = (8, 9, 10),
    feature_names: Sequence[str] = FEATURES,
    seed: int = 0,
) -> StageWorld:
    """Return races whose result depends on the market and on one column the market ignores.

    ``ug`` carries the hidden strength, so a model that reads it beats the market. Two races
    run on each day, and the one with the larger identifier freezes first. The last day of
    every year is 28 December and the first 4 January, so the results of the last day are not
    yet usable at the first freeze of the next year.
    """
    rng = np.random.default_rng(seed)
    race_ids: list[str] = []
    freezes: list[datetime] = []
    race_sizes: list[int] = []
    blocks: list[np.ndarray] = []
    finishes: list[np.ndarray] = []
    prices: list[np.ndarray] = []
    for year in years:
        first, last = date(year, 1, 4), date(year, 12, 28)
        for index in range(races_per_year):
            day = first + (last - first) * (index // 2) // max((races_per_year - 1) // 2, 1)
            size = int(sizes[index % len(sizes)])
            race_ids.append(f"{day:%Y%m%d}0501{index % 12 + 1:02d}{index % 90 + 10}")
            minute = 30 if index % 2 == 0 else 0
            freezes.append(datetime(day.year, day.month, day.day, 6, minute, tzinfo=UTC))
            race_sizes.append(size)
            market = rng.normal(0, 0.8, size)
            hidden = rng.normal(0, 0.8, size)
            share = np.exp(market) / np.exp(market).sum()
            columns = {
                "m5_lq": np.log(share),
                "m5_o": 0.8 / share,
                "early_rel": np.where(rng.random(size) < 0.1, np.nan, rng.normal(0, 0.2, size)),
                "ug": hidden,
                "kal_l3~": rng.normal(0, 0.5, size),
            }
            block = np.stack(
                [columns.get(name, rng.normal(0, 1, size)) for name in feature_names], axis=1
            )
            blocks.append(block.astype(np.float32))
            finishes.append(np.argsort(np.argsort(-(market + hidden + rng.gumbel(size=size)))) + 1)
            prices.append(0.8 / share * np.exp(rng.normal(0, 0.1, size) - 0.2 * hidden))
    order = np.argsort(race_ids, kind="stable").tolist()
    race_sizes = [race_sizes[race] for race in order]
    offsets = offsets_of_sizes(np.array(race_sizes, dtype=np.int64))
    rows = int(offsets[-1])
    inputs = StageInputs(
        race_ids=tuple(race_ids[race] for race in order),
        years=np.array([int(race_ids[race][:4]) for race in order], dtype=np.int64),
        freeze_at=tuple(freezes[race] for race in order),
        offsets=offsets,
        horse_ids=tuple(f"h{row:06d}" for row in range(rows)),
        horse_numbers=np.concatenate([np.arange(1, size + 1) for size in race_sizes]),
        features=np.concatenate([blocks[race] for race in order]),
        feature_names=tuple(feature_names),
    )
    return StageWorld(
        inputs,
        np.concatenate([finishes[race] for race in order]).astype(np.int64),
        np.concatenate([prices[race] for race in order]),
    )


def with_features(world: StageWorld, features: np.ndarray) -> StageWorld:
    """Return the world with another feature matrix."""
    return replace(world, inputs=replace(world.inputs, features=features))


def write_datamart(
    path: Path, world: StageWorld, *, quote_cutoff_minutes: int = 5, snapshot_id: str = "one"
) -> tuple[Path, str]:
    """Publish the world as a real as-of datamart and return its manifest SHA-256.

    ``world`` must have every contract column.
    """
    path.mkdir(parents=True)
    writer = AsofDatamartWriter(path)
    inputs = world.inputs
    years = sorted(set(inputs.years.tolist()))
    for year in years:
        chosen = [race for race in range(len(inputs.race_ids)) if inputs.years[race] == year]
        chosen.sort(key=lambda race: (inputs.freeze_at[race], inputs.race_ids[race]))
        rows = np.concatenate(
            [np.arange(inputs.offsets[race], inputs.offsets[race + 1]) for race in chosen]
        )
        names = [inputs.race_ids[race] for race in chosen]
        sizes = [int(inputs.sizes[race]) for race in chosen]
        keys = {
            "race_id": [name for name, size in zip(names, sizes, strict=True) for _ in range(size)],
            "horse_id": [inputs.horse_ids[row] for row in rows.tolist()],
        }
        values = inputs.features[rows]
        finish = world.finish[rows]
        odds = world.final_odds[rows]
        started = np.isfinite(odds)
        starts = [inputs.freeze_at[race] + timedelta(minutes=5) for race in chosen]
        cutoff = timedelta(minutes=quote_cutoff_minutes)
        writer.write_year(
            AsofYear(
                year,
                _table(
                    {
                        **keys,
                        "horse_number": inputs.horse_numbers[rows].tolist(),
                        **{
                            name: pa.array(values[:, index], pa.float32(), from_pandas=True)
                            for index, name in enumerate(inputs.feature_names)
                        },
                    },
                    ROW_SCHEMA,
                ),
                _table(
                    {
                        "race_id": names,
                        "race_date": [datetime.strptime(name[:8], "%Y%m%d") for name in names],
                        "scheduled_start_at": starts,
                        "freeze_at": [inputs.freeze_at[race] for race in chosen],
                        "quote_published_at": [start - cutoff for start in starts],
                        "card_size": sizes,
                        "runner_count": sizes,
                    },
                    RACE_SCHEMA,
                ),
                _table(
                    {
                        **keys,
                        "finish_position": [value or None for value in finish.tolist()],
                        "abnormal_code": [0] * len(rows),
                        "started": started.tolist(),
                        "final_win_odds": pa.array(odds, pa.float64(), from_pandas=True),
                        "label_usable_after": [usable_after(name) for name in keys["race_id"]],
                    },
                    LABEL_SCHEMA,
                ),
                (),
            )
        )
    writer.finish(
        {
            "rules": contract_metadata(),
            "rules_sha256": contract_sha256(),
            "target_period": {"start": f"{years[0]}-01-01", "end": f"{years[-1]}-12-31"},
            "quote_cutoff_minutes": quote_cutoff_minutes,
            "snapshot": {"snapshot_id": snapshot_id},
            "history": {},
            "fitted_sha256": {},
        },
        provenance={},
    )
    return path, file_sha256(path / "manifest.json")


def _table(columns: Mapping[str, object], schema: pa.Schema) -> pa.Table:
    arrays = []
    for field in schema:
        values = columns[field.name]
        arrays.append(values if isinstance(values, pa.Array) else pa.array(values, field.type))
    return pa.Table.from_arrays(arrays, schema=schema)
