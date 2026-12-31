"""Persist and validate the as-of history datamart, column by column.

Features and labels live in separate files with separate readers, so a caller that
reads features never opens a result. Every reader is pinned by the manifest SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import cast

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from data.loader.file_hash import file_sha256
from data.loader.read_parquet import read_parquet
from data.saver.write_json import write_json
from data.saver.write_parquet import write_parquet
from make_datamart.combination_results import PAYOUT_STATUSES
from make_features.asof_history.combinations import runner_pairs, runner_trios
from make_features.asof_history.contract import (
    ASOF_COLUMNS,
    FREEZE_OFFSET_MINUTES,
    RULE_VERSION,
    RUNNER_SLOTS,
    contract_metadata,
    contract_sha256,
)
from make_features.asof_history.history import IntArray, first_usable_day

TIMESTAMP = pa.timestamp("us", tz="UTC")
KEY_FIELDS = (
    pa.field("race_id", pa.string(), nullable=False),
    pa.field("horse_id", pa.string(), nullable=False),
    pa.field("horse_number", pa.int16(), nullable=False),
)
ROW_SCHEMA = pa.schema([*KEY_FIELDS, *(pa.field(c.name, pa.float32()) for c in ASOF_COLUMNS)])
RACE_SCHEMA = pa.schema(
    [
        pa.field("race_id", pa.string(), nullable=False),
        pa.field("race_date", pa.date32(), nullable=False),
        pa.field("scheduled_start_at", TIMESTAMP, nullable=False),
        pa.field("freeze_at", TIMESTAMP, nullable=False),
        pa.field("quote_published_at", TIMESTAMP, nullable=False),
        pa.field("card_size", pa.int16(), nullable=False),
        pa.field("runner_count", pa.int16(), nullable=False),
    ]
)
LABEL_SCHEMA = pa.schema(
    [
        *KEY_FIELDS[:2],
        pa.field("finish_position", pa.int16()),
        pa.field("abnormal_code", pa.int8()),
        pa.field("started", pa.bool_(), nullable=False),
        pa.field("final_win_odds", pa.float64()),
        pa.field("label_usable_after", TIMESTAMP, nullable=False),
    ]
)
# One row per race. Lists follow the runners in horse-number order: one value per runner,
# or per pair or triple in ``combinations`` order.
QUINELLA_SCHEMA = pa.schema(
    [
        pa.field("race_id", pa.string(), nullable=False),
        pa.field("quinella_published_at", TIMESTAMP),
        pa.field("odds", pa.list_(pa.float32()), nullable=False),
    ]
)
FINAL_ODDS_COLUMNS = (
    "final_quinella_odds",
    "final_wide_low",
    "final_wide_high",
    "final_trio_odds",
)
PAYOUT_COLUMNS = ("win_payouts", "quinella_payouts", "wide_payouts", "trio_payouts")
COMBINATION_SCHEMA = pa.schema(
    [
        pa.field("race_id", pa.string(), nullable=False),
        pa.field("payout_status", pa.string(), nullable=False),
        pa.field("unlisted_payouts", pa.int16(), nullable=False),
        *(pa.field(name, pa.list_(pa.float32()), nullable=False) for name in FINAL_ODDS_COLUMNS),
        *(pa.field(name, pa.list_(pa.float64())) for name in PAYOUT_COLUMNS),
    ]
)


@dataclass(frozen=True)
class AsofYear:
    """Hold one year's tables in (freeze_at, race_id, horse_number) order, and its holds.

    ``quinella`` is known at freeze; ``labels`` and ``combinations`` hold results.
    """

    year: int
    rows: pa.Table
    races: pa.Table
    labels: pa.Table
    quinella: pa.Table
    combinations: pa.Table
    held: tuple[dict[str, str], ...]


_DAY = 86_400_000_000
_JST_OFFSET = 9 * 3_600_000_000
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
_FORMAT = "asof_history_datamart"
# Version 2 added quote_cutoff_minutes (ADR-060 Amendment 1), version 3 the combination files
# (Amendment 2). No reader of an older version exists.
_FORMAT_VERSION = 3
_MANIFEST_KEYS = frozenset(
    {
        "format",
        "format_version",
        "rules",
        "rules_sha256",
        "target_period",
        "quote_cutoff_minutes",
        "snapshot",
        "history",
        "fitted_sha256",
        "held_races",
        "partitions",
        "provenance",
    }
)
_FILES = {
    "rows": "part-0.parquet",
    "races": "races.parquet",
    "labels": "labels.parquet",
    "quinella": "quinella.parquet",
    "combinations": "combinations.parquet",
}
_SCHEMAS = {
    "rows": ROW_SCHEMA,
    "races": RACE_SCHEMA,
    "labels": LABEL_SCHEMA,
    "quinella": QUINELLA_SCHEMA,
    "combinations": COMBINATION_SCHEMA,
}
_PARTITION_KEYS = frozenset({"year", *_FILES})
_HEX64 = re.compile(r"[0-9a-f]{64}")
_HELD_KEYS = {"race_id", "stage", "reason"}


@dataclass(frozen=True)
class AsofFeaturesRead:
    """Return validated feature rows and races of the requested years.

    ``held`` lists the races of the same years that have no rows, with their reasons.
    """

    manifest_sha256: str
    manifest: Mapping[str, object]
    rows: pa.Table
    races: pa.Table
    held: tuple[Mapping[str, str], ...]


class AsofDatamartWriter:
    """Write yearly partitions into empty staging, then the held races and manifest."""

    def __init__(self, path: Path) -> None:
        if not path.is_dir() or any(path.iterdir()):
            raise ValueError("as-of datamart staging must be an existing empty directory")
        self._path = path
        self._partitions: list[dict[str, object]] = []
        self._held: list[Mapping[str, str]] = []

    def write_year(self, year: AsofYear) -> None:
        """Write one year's files; an empty year is written too."""
        if self._partitions and cast(int, self._partitions[-1]["year"]) >= year.year:
            raise ValueError("as-of datamart partitions must be written in year order")
        directory = self._path / f"year={year.year}"
        directory.mkdir()
        entry: dict[str, object] = {"year": year.year}
        for kind, table in (
            ("rows", year.rows),
            ("races", year.races),
            ("labels", year.labels),
            ("quinella", year.quinella),
            ("combinations", year.combinations),
        ):
            if not table.schema.equals(_SCHEMAS[kind]):
                raise ValueError(f"as-of datamart {kind} schema differs from the format")
            path = directory / _FILES[kind]
            write_parquet(table, path)
            entry[kind] = {"sha256": file_sha256(path), "count": table.num_rows}
        self._partitions.append(entry)
        self._held.extend(year.held)

    def finish(self, manifest: Mapping[str, object], *, provenance: Mapping[str, object]) -> str:
        """Write held races and the manifest, re-read everything and return its identity."""
        held_path = self._path / "held_races.json"
        held = sorted((dict(item) for item in self._held), key=lambda item: item["race_id"])
        write_json(held_path, {"held_races": held}, overwrite=False)
        write_json(
            self._path / "manifest.json",
            {
                "format": _FORMAT,
                "format_version": _FORMAT_VERSION,
                **manifest,
                "held_races": {"sha256": file_sha256(held_path), "count": len(held)},
                "partitions": self._partitions,
                "provenance": dict(provenance),
            },
            overwrite=False,
        )
        identity = file_sha256(self._path / "manifest.json")
        cutoff = cast(int, manifest["quote_cutoff_minutes"])
        for partition in self._partitions:
            years = [cast(int, partition["year"])]
            for reader in (
                read_asof_features,
                read_asof_labels,
                read_asof_quinella,
                read_asof_combination_results,
            ):
                reader(
                    self._path, manifest_sha256=identity, years=years, quote_cutoff_minutes=cutoff
                )
        return identity


def read_asof_features(
    path: Path,
    *,
    manifest_sha256: str,
    years: Sequence[int] | None = None,
    columns: Sequence[str] | None = None,
    quote_cutoff_minutes: int = FREEZE_OFFSET_MINUTES,
) -> AsofFeaturesRead:
    """Read validated feature rows of the chosen years and columns; never a label.

    Args:
        path: The published datamart directory.
        manifest_sha256: The expected identity of ``manifest.json``.
        years: The calendar years to read; every partition by default.
        columns: The feature names to return, in this order; all by default.
        quote_cutoff_minutes: The cutoff the datamart must have been built with, so that
            features of a simulated late feed are never read by accident.

    Raises:
        ValueError: If a file, version, column or row invariant does not hold.
    """
    names = [column.name for column in ASOF_COLUMNS]
    chosen = names if columns is None else list(columns)
    if len(set(chosen)) != len(chosen) or set(chosen) - set(names):
        raise ValueError("as-of features must be unique names of the contract")
    manifest = _read_manifest(path, manifest_sha256, quote_cutoff_minutes)
    held = _read_held(path, manifest)
    keys = ROW_SCHEMA.names[:3]
    rows, races = [], []
    chosen_years = set()
    for partition in _partitions(manifest, years):
        year = cast(int, partition["year"])
        chosen_years.add(year)
        row = _read_file(path, partition, "rows").select([*keys, *chosen])
        race = _read_file(path, partition, "races")
        _check_rows(year, row, race, manifest)
        if set(race["race_id"].to_pylist()) & {item["race_id"] for item in held}:
            raise ValueError(f"as-of datamart {year}: a held race has feature rows")
        rows.append(row)
        races.append(race)
    return AsofFeaturesRead(
        manifest_sha256,
        manifest,
        pa.concat_tables(rows),
        pa.concat_tables(races),
        tuple(item for item in held if int(item["race_id"][:4]) in chosen_years),
    )


def read_asof_labels(
    path: Path,
    *,
    manifest_sha256: str,
    years: Sequence[int] | None = None,
    quote_cutoff_minutes: int = FREEZE_OFFSET_MINUTES,
) -> pa.Table:
    """Read the results of the chosen years, in the order of the feature rows."""
    manifest = _read_manifest(path, manifest_sha256, quote_cutoff_minutes)
    tables = []
    for partition in _partitions(manifest, years):
        labels = _read_file(path, partition, "labels")
        rows = _read_file(path, partition, "rows")
        races = _read_file(path, partition, "races")
        year = cast(int, partition["year"])
        _check_rows(year, rows, races, manifest)
        for name in ("race_id", "horse_id"):
            if not labels[name].equals(rows[name]):
                raise ValueError(f"as-of datamart {year}: labels do not match rows")
        _check_labels(year, labels)
        tables.append(labels)
    return pa.concat_tables(tables)


def read_asof_quinella(
    path: Path,
    *,
    manifest_sha256: str,
    years: Sequence[int] | None = None,
    quote_cutoff_minutes: int = FREEZE_OFFSET_MINUTES,
) -> pa.Table:
    """Read the freeze-time quinella odds of the chosen years, race by race; never a result."""
    manifest = _read_manifest(path, manifest_sha256, quote_cutoff_minutes)
    tables = []
    for partition in _partitions(manifest, years):
        quinella = _read_file(path, partition, "quinella")
        races = _read_file(path, partition, "races")
        _check_quinella(cast(int, partition["year"]), quinella, races, manifest)
        tables.append(quinella)
    return pa.concat_tables(tables)


def read_asof_combination_results(
    path: Path,
    *,
    manifest_sha256: str,
    years: Sequence[int] | None = None,
    quote_cutoff_minutes: int = FREEZE_OFFSET_MINUTES,
) -> pa.Table:
    """Read the final odds and payouts of the chosen years, race by race.

    A combination without a payout lost, unless one of its horses has ``started`` false in
    the labels: then the stake was refunded.
    """
    manifest = _read_manifest(path, manifest_sha256, quote_cutoff_minutes)
    tables = []
    for partition in _partitions(manifest, years):
        combinations = _read_file(path, partition, "combinations")
        races = _read_file(path, partition, "races")
        _check_combinations(cast(int, partition["year"]), combinations, races)
        tables.append(combinations)
    return pa.concat_tables(tables)


def _read_manifest(
    path: Path, expected_sha256: str, quote_cutoff_minutes: int
) -> dict[str, object]:
    if _HEX64.fullmatch(expected_sha256) is None:
        raise ValueError("manifest_sha256 must be 64 lowercase hexadecimal digits")
    content = (path / "manifest.json").read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise ValueError("as-of datamart manifest differs from its pinned SHA-256")
    manifest = json.loads(content)
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
        raise ValueError("as-of datamart manifest has missing or unsupported keys")
    if manifest["format"] != _FORMAT or manifest["format_version"] != _FORMAT_VERSION:
        raise ValueError("unsupported as-of datamart format")
    rules = manifest["rules"]
    if not isinstance(rules, dict) or rules.get("rule_version") != RULE_VERSION:
        raise ValueError("unsupported as-of rule version")
    if manifest["rules_sha256"] != contract_sha256() or rules != json.loads(
        json.dumps(contract_metadata())
    ):
        raise ValueError("as-of rules or columns differ from this code")
    if manifest["quote_cutoff_minutes"] != quote_cutoff_minutes:
        raise ValueError(
            f"as-of datamart has a quote cutoff of {manifest['quote_cutoff_minutes']} minutes, "
            f"not {quote_cutoff_minutes}"
        )
    return manifest


def _read_held(path: Path, manifest: Mapping[str, object]) -> tuple[Mapping[str, str], ...]:
    entry = cast(Mapping[str, object], manifest["held_races"])
    source = path / "held_races.json"
    if file_sha256(source) != entry["sha256"]:
        raise ValueError("as-of datamart held races differ from the manifest")
    content = json.loads(source.read_text(encoding="utf-8"))
    held = content.get("held_races") if isinstance(content, dict) else None
    if (
        not isinstance(held, list)
        or len(held) != entry["count"]
        or any(not isinstance(item, dict) or set(item) != _HELD_KEYS for item in held)
    ):
        raise ValueError("as-of datamart held races are malformed")
    if len({item["race_id"] for item in held}) != len(held):
        raise ValueError("as-of datamart held races must be unique")
    return tuple(held)


def _partitions(
    manifest: Mapping[str, object], years: Sequence[int] | None
) -> list[Mapping[str, object]]:
    partitions = cast(list[Mapping[str, object]], manifest["partitions"])
    if any(set(partition) != _PARTITION_KEYS for partition in partitions):
        raise ValueError("as-of datamart partitions are malformed")
    available = [cast(int, partition["year"]) for partition in partitions]
    first, last = _target_period(manifest)
    if available != list(range(first.year, last.year + 1)):
        raise ValueError("as-of datamart partitions do not cover the target period")
    if years is None:
        return partitions
    if not years or set(years) - set(available):
        raise ValueError("as-of datamart does not hold every requested year")
    return [partition for partition in partitions if partition["year"] in set(years)]


def _read_file(path: Path, partition: Mapping[str, object], kind: str) -> pa.Table:
    year, entry = partition["year"], cast(Mapping[str, object], partition[kind])
    source = path / f"year={year}" / _FILES[kind]
    if file_sha256(source) != entry["sha256"]:
        raise ValueError(f"as-of datamart {year}: {kind} differ from the manifest")
    table = read_parquet(source)
    if not table.schema.equals(_SCHEMAS[kind]) or table.num_rows != entry["count"]:
        raise ValueError(f"as-of datamart {year}: {kind} do not follow the format")
    if any(table[field.name].null_count for field in table.schema if not field.nullable):
        raise ValueError(f"as-of datamart {year}: {kind} miss a required value")
    return table


def _target_period(manifest: Mapping[str, object]) -> tuple[date, date]:
    period = cast(Mapping[str, str], manifest["target_period"])
    return date.fromisoformat(period["start"]), date.fromisoformat(period["end"])


def _check_labels(year: int, labels: pa.Table) -> None:
    """Require plausible positions, usable from midnight (JST) after the whole delay."""
    raced = np.array([_epoch_day(name) for name in labels["race_id"].to_pylist()], dtype=np.int64)
    usable = labels["label_usable_after"].cast(pa.int64()).to_numpy()
    if not np.array_equal(usable + _JST_OFFSET, first_usable_day(raced) * _DAY):
        raise ValueError(f"as-of datamart {year}: labels have a wrong usable time")
    finish = labels["finish_position"].drop_null().to_numpy()
    if np.any((finish < 1) | (finish > RUNNER_SLOTS)):
        raise ValueError(f"as-of datamart {year}: a finishing position is out of range")
    winners = labels.filter(pc.equal(labels["finish_position"], 1))["race_id"]
    if set(winners.to_pylist()) != set(labels["race_id"].to_pylist()):
        raise ValueError(f"as-of datamart {year}: a race has no winner")


def _check_quinella(
    year: int, quinella: pa.Table, races: pa.Table, manifest: Mapping[str, object]
) -> None:
    """Require one priced or missing pair of runners each, published before the cutoff."""
    pairs = _counts(len(runner_pairs(size)[0]) for size in _race_sizes(year, quinella, races))
    odds = quinella["odds"]
    _check_lists(year, odds, "odds", pairs, floor=0.0)
    published = quinella["quinella_published_at"]
    start = races["scheduled_start_at"].cast(pa.int64()).to_numpy()
    cutoff = cast(int, manifest["quote_cutoff_minutes"]) * 60_000_000
    known = published.is_valid().to_numpy()
    if np.any((published.cast(pa.int64()).fill_null(0).to_numpy() > start - cutoff) & known):
        raise ValueError(f"as-of datamart {year}: a quinella was published after the cutoff")
    priced = np.repeat(known, pairs)
    if np.any(~priced & pc.list_flatten(odds).is_valid().to_numpy()):
        raise ValueError(f"as-of datamart {year}: quinella odds have no publication")


def _check_combinations(year: int, combinations: pa.Table, races: pa.Table) -> None:
    """Require complete lists, ordered wide bounds, and payouts exactly in settled races."""
    sizes = _race_sizes(year, combinations, races)
    pairs = _counts(len(runner_pairs(size)[0]) for size in sizes)
    trios = _counts(len(runner_trios(size)[0]) for size in sizes)
    status = combinations["payout_status"].to_pylist()
    if set(status) - set(PAYOUT_STATUSES):
        raise ValueError(f"as-of datamart {year}: a payout status is unknown")
    for name, lengths in zip(FINAL_ODDS_COLUMNS, (pairs, pairs, pairs, trios), strict=True):
        _check_lists(year, combinations[name], name, lengths, floor=0.0)
    low, high = (
        pc.list_flatten(combinations[name]).to_numpy()
        for name in ("final_wide_low", "final_wide_high")
    )
    if np.any(low > high):
        raise ValueError(f"as-of datamart {year}: wide odds have crossed bounds")
    final = np.array([value == "final" for value in status], dtype=np.bool_)
    runners = _counts(sizes)
    for name, lengths in zip(PAYOUT_COLUMNS, (runners, pairs, pairs, trios), strict=True):
        column = combinations[name]
        if not np.array_equal(column.is_valid().to_numpy(), final):
            raise ValueError(f"as-of datamart {year}: {name} do not follow the payout status")
        _check_lists(year, column, name, np.where(final, lengths, 0), floor=None)
    winners = combinations["win_payouts"].to_pylist()
    unlisted = combinations["unlisted_payouts"].to_numpy()
    if np.any(unlisted < 0) or any(
        settled and not any(paid) and not outside
        for settled, paid, outside in zip(final.tolist(), winners, unlisted.tolist(), strict=True)
    ):
        raise ValueError(f"as-of datamart {year}: a settled race paid no winner")


def _race_sizes(year: int, table: pa.Table, races: pa.Table) -> list[int]:
    if not table["race_id"].equals(races["race_id"]):
        raise ValueError(f"as-of datamart {year}: combinations do not match races")
    return cast(list[int], races["runner_count"].to_pylist())


def _counts(values: Iterable[int]) -> IntArray:
    """Return counts as integers, also for a year without a race."""
    return np.array(list(values), dtype=np.int64)


def _check_lists(
    year: int, column: pa.ChunkedArray, name: str, lengths: IntArray, *, floor: float | None
) -> None:
    """Require one finite value per combination; odds may be missing and exceed ``floor``."""
    actual = pc.fill_null(pc.list_value_length(column), 0).to_numpy()
    if not np.array_equal(actual, lengths):
        raise ValueError(f"as-of datamart {year}: {name} must hold one value per combination")
    values = pc.list_flatten(column)
    if floor is None and values.null_count:
        raise ValueError(f"as-of datamart {year}: {name} miss a payout")
    known = values.drop_null().to_numpy()
    if np.any(~np.isfinite(known)) or np.any(known < 0 if floor is None else known <= floor):
        raise ValueError(f"as-of datamart {year}: {name} hold an invalid value")


def _epoch_day(race_id: str) -> int:
    return date.fromisoformat(race_id[:8]).toordinal() - _EPOCH_ORDINAL


def _check_rows(year: int, rows: pa.Table, races: pa.Table, manifest: Mapping[str, object]) -> None:
    """Check that rows are the races' runners, race by race and in horse order."""

    def require(condition: bool, message: str) -> None:
        if not condition:
            raise ValueError(f"as-of datamart {year}: {message}")

    identities = races["race_id"].to_pylist()
    require(len(set(identities)) == len(identities), "races must be unique")
    require(all(name[:4] == str(year) for name in identities), "a race belongs to another year")
    first, last = _target_period(manifest)
    days = races["race_date"].to_pylist()
    require(
        all(f"{day:%Y%m%d}" == name[:8] for day, name in zip(days, identities, strict=True)),
        "a race date differs from its race key",
    )
    require(all(first <= day <= last for day in days), "a race lies outside the target period")
    start = races["scheduled_start_at"].cast(pa.int64()).to_numpy()
    raced = np.array([_epoch_day(name) for name in identities], dtype=np.int64)
    require(np.array_equal((start + _JST_OFFSET) // _DAY, raced), "a race starts on another date")
    offset = pc.subtract(
        races["scheduled_start_at"].cast(pa.int64()), races["freeze_at"].cast(pa.int64())
    )
    require(
        set(offset.to_pylist()) <= {FREEZE_OFFSET_MINUTES * 60_000_000},
        "freeze must follow the fixed offset",
    )
    require(
        not pc.any(pc.greater(races["runner_count"], races["card_size"]), min_count=0).as_py(),
        "a race has more runners than its card",
    )
    order = list(zip(races["freeze_at"].cast(pa.int64()).to_pylist(), identities, strict=True))
    require(order == sorted(order), "races must be ordered by freeze and race")
    counts = races["runner_count"].to_pylist()
    expected = [name for name, count in zip(identities, counts, strict=True) for _ in range(count)]
    require(rows["race_id"].to_pylist() == expected, "rows do not match the races")
    numbers = rows["horse_number"].to_pylist()
    require(all(1 <= number <= RUNNER_SLOTS for number in numbers), "a horse number is invalid")
    pairs = zip(expected, expected[1:], numbers, numbers[1:], strict=False)
    require(
        all(race != following or number < after for race, following, number, after in pairs),
        "horse numbers must increase within a race",
    )
    horses = set(zip(expected, rows["horse_id"].to_pylist(), strict=True))
    require(len(horses) == len(expected), "a horse appears twice in a race")
    require(
        not any(
            pc.any(pc.is_inf(rows[name]), min_count=0).as_py() for name in rows.column_names[3:]
        ),
        "a feature is infinite",
    )
    published = races["quote_published_at"].cast(pa.int64()).to_numpy()
    cutoff = cast(int, manifest["quote_cutoff_minutes"]) * 60_000_000
    require(not np.any(published > start - cutoff), "a quote was published after the cutoff")
