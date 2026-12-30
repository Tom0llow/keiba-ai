"""Assemble the as-of history datamart one calendar year at a time, without I/O.

The caller decodes the complete history once and supplies each year's publications. The
base columns of every target are calculated together; each race then goes through the
same freeze step that the race day uses.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Final

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.compute as pc

from make_datamart.combination_results import CombinationResults, RaceCombinations
from make_datamart.tables.asof import (
    COMBINATION_SCHEMA,
    LABEL_SCHEMA,
    QUINELLA_SCHEMA,
    RACE_SCHEMA,
    ROW_SCHEMA,
    TIMESTAMP,
    AsofYear,
)
from make_features.asof_history.card import calculate_base
from make_features.asof_history.contract import (
    ASOF_COLUMNS,
    FIRST_TARGET_DATE,
    FREEZE_OFFSET_MINUTES,
    NEVER_STARTED_CODES,
    QUOTE_LEADS,
    contract_metadata,
    contract_sha256,
)
from make_features.asof_history.field import RaceFeatures, calculate_race
from make_features.asof_history.history import FloatArray, IntArray, first_usable_day
from make_features.asof_history.market import publication_positions
from make_features.asof_history.outcomes import decided_races
from make_features.asof_history.source import (
    DIRT,
    JUMP,
    TURF,
    EntryTable,
    QuinellaQuotes,
    RaceTable,
    UnusedRaces,
    WinPlaceQuotes,
    WorkoutTable,
    decode_publication_times,
    epoch_day,
)

_JST_OFFSET_MINUTES: Final = 9 * 60
_MICROSECONDS_PER_MINUTE: Final = 60_000_000


class AsofDatamartBuilder:
    """Calculate the base columns once, then complete the target races year by year."""

    def __init__(
        self,
        races: RaceTable,
        entries: EntryTable,
        workouts: Mapping[str, WorkoutTable],
        *,
        unused: UnusedRaces,
        target_start: date,
        target_end: date,
        quote_cutoff_minutes: int = FREEZE_OFFSET_MINUTES,
    ) -> None:
        """Calculate the base columns of every final flat race of the period.

        ``unused`` names the races without a final result, so that the flat ones of the
        period are held instead of vanishing. A ``quote_cutoff_minutes`` above the freeze
        offset treats every later publication as missing, as on a race day whose feed is
        late; it exists to evaluate a model, never to train one.
        """
        validate_target_period(target_start, target_end)
        validate_quote_cutoff(quote_cutoff_minutes)
        in_period = (races.day >= epoch_day(target_start)) & (races.day <= epoch_day(target_end))
        candidates = races.final & in_period & (races.surface != JUMP)
        has_card = np.bincount(entries.race, minlength=len(races)) > 0
        decided = decided_races(races, entries)
        known_track = np.isin(races.surface, (TURF, DIRT))
        # A winner without a permanent number decides a race that may hold no other row.
        targets = candidates & known_track & has_card & decided
        self._races = races
        self._entries = entries
        self._decided = decided
        self._period = (target_start, target_end)
        self._unused = unused
        self._cutoff = quote_cutoff_minutes
        first_day, last_day = (f"{day:%Y%m%d}" for day in self._period)
        self._held = [
            _hold(identity, "result", "result_not_final")
            for identity in unused.without_result
            if first_day <= identity[:8] <= last_day
        ]
        for rows, stage, reason in (
            (candidates & ~known_track, "card", "track_unknown"),
            (candidates & known_track & ~has_card, "card", "card_missing"),
            (candidates & known_track & has_card & ~decided, "result", "result_missing"),
        ):
            self._held.extend(_hold(str(name), stage, reason) for name in races.race_id[rows])
        if not np.any(targets):
            raise ValueError("the target period has no central flat race with a final result")
        self._base = calculate_base(races, entries, workouts, targets)
        race = entries.race[self._base.entry]
        starts = np.searchsorted(race, np.arange(len(races)), side="left")
        stops = np.searchsorted(race, np.arange(len(races)), side="right")
        self._bounds = {
            index: (int(starts[index]), int(stops[index]))
            for index in np.flatnonzero(targets).tolist()
        }

    @property
    def years(self) -> range:
        """Return the calendar years that receive a partition."""
        return range(self._period[0].year, self._period[1].year + 1)

    def publications(
        self, table: pa.Table, year: int, leads: tuple[int, ...]
    ) -> list[tuple[str, str | None]]:
        """Choose the publications one year's freeze steps read, from keys and clocks only.

        A lead inside the cutoff selects the last publication before the cutoff instead.
        """
        leads = tuple(max(lead, self._cutoff) for lead in leads)
        race_id, minute, rows = decode_publication_times(table)
        clocks = table["HappyoTime"].take(pa.array(rows)).to_pylist()
        chosen: set[tuple[str, str | None]] = set()
        for race in self._year_races(year):
            identity, start = self._races.race_id[race], int(self._races.start_minute[race])
            if start < 0:
                continue
            first = int(np.searchsorted(race_id, identity, side="left"))
            stop = int(np.searchsorted(race_id, identity, side="right"))
            for position in publication_positions(minute[first:stop], start, leads).values():
                if position >= 0:
                    chosen.add((str(identity), clocks[first + position]))
        return sorted(chosen, key=lambda pair: (pair[0], pair[1] or ""))

    def build_year(
        self,
        year: int,
        win_place: WinPlaceQuotes,
        quinella: QuinellaQuotes,
        results: CombinationResults,
    ) -> AsofYear:
        """Complete every target race of one year, or hold it with its reason.

        ``results`` reaches the label tables only.

        Raises:
            ValueError: If a target race has a publication newer than the cutoff.
        """
        complete: list[tuple[int, IntArray, RaceFeatures]] = []
        held = [item for item in self._held if int(item["race_id"][:4]) == year]
        for race in self._year_races(year):
            start, stop = self._bounds[race]
            entry = self._base.entry[start:stop]
            identity = str(self._races.race_id[race])
            start_minute = int(self._races.start_minute[race])
            singles, pairs = win_place.of_race(identity), quinella.of_race(identity)
            for minutes in (singles.minute, pairs.minute):
                if np.any(minutes > start_minute - self._cutoff):
                    raise ValueError(f"race {identity} has a publication after the quote cutoff")
            features = calculate_race(
                self._base.values[start:stop],
                self._entries.number[entry],
                start_minute,
                singles,
                pairs,
            )
            if isinstance(features, str):
                held.append(_hold(identity, "freeze", features))
                continue
            runners = entry[features.runners]
            if not np.any(self._entries.finish[runners] == 1):
                held.append(_hold(identity, "result", "winner_without_quote"))
                continue
            complete.append((race, runners, features))
        return AsofYear(
            year,
            self._row_table(complete),
            self._race_table(complete),
            self._label_table(complete),
            self._quinella_table(complete),
            self._combination_table(complete, results),
            tuple(held),
        )

    def manifest(self, *, snapshot: Mapping[str, object]) -> dict[str, object]:
        """Return the semantic manifest; the writer adds the files."""
        races = self._races
        # A result is late when some target could have used the race before it was created.
        first_target, last_target = (epoch_day(day) for day in self._period)
        usable = first_usable_day(races.day)
        late = races.final & (usable <= last_target)
        late &= races.made_day >= np.maximum(usable, first_target)
        return {
            "rules": contract_metadata(),
            "rules_sha256": contract_sha256(),
            "target_period": {
                "start": self._period[0].isoformat(),
                "end": self._period[1].isoformat(),
            },
            "quote_cutoff_minutes": self._cutoff,
            "snapshot": dict(snapshot),
            "history": {
                "races": len(races),
                "entries": len(self._entries),
                "entries_without_number": self._entries.without_number,
                "races_created_after_boundary": int(np.count_nonzero(late)),
                "races_without_result": len(self._unused.without_result)
                + len(self._unused.jumps_without_result)
                + int(np.count_nonzero(races.final & ~self._decided)),
                "races_cancelled": self._unused.cancelled,
            },
            "fitted_sha256": {
                name: _array_sha256(values) for name, values in sorted(self._base.fitted.items())
            },
        }

    def _year_races(self, year: int) -> list[int]:
        races = self._races
        chosen = [race for race in self._bounds if races.year[race] == year]
        return sorted(chosen, key=lambda race: (races.start_minute[race], races.race_id[race]))

    def _row_table(self, complete: Sequence[tuple[int, IntArray, RaceFeatures]]) -> pa.Table:
        entry = _joined([rows for _, rows, _ in complete])
        values = (
            np.concatenate([features.values for _, _, features in complete])
            if complete
            else np.empty((0, len(ASOF_COLUMNS)), dtype=np.float32)
        )
        return pa.Table.from_arrays(
            [
                *self._keys(entry),
                pa.array(self._entries.number[entry].astype(np.int16)),
                *(_nullable(values[:, position]) for position in range(len(ASOF_COLUMNS))),
            ],
            schema=ROW_SCHEMA,
        )

    def _race_table(self, complete: Sequence[tuple[int, IntArray, RaceFeatures]]) -> pa.Table:
        race = np.array([index for index, _, _ in complete], dtype=np.int64)
        start = self._races.start_minute[race]
        published = np.array([f.published_minute for _, _, f in complete], dtype=np.int64)
        return pa.Table.from_arrays(
            [
                pa.array(self._races.race_id[race], pa.string()),
                pa.array(self._races.day[race].astype(np.int32)).cast(pa.date32()),
                _utc(start),
                _utc(start - FREEZE_OFFSET_MINUTES),
                _utc(published),
                pa.array([len(f.runners) for _, _, f in complete], pa.int16()),
                pa.array([len(rows) for _, rows, _ in complete], pa.int16()),
            ],
            schema=RACE_SCHEMA,
        )

    def _label_table(self, complete: Sequence[tuple[int, IntArray, RaceFeatures]]) -> pa.Table:
        entries = self._entries
        entry = _joined([rows for _, rows, _ in complete])
        finish, abnormal = entries.finish[entry], entries.abnormal[entry]
        placed = finish > 0
        coded = np.isfinite(abnormal)
        usable = first_usable_day(self._races.day[entries.race[entry]]) * 1440
        return pa.Table.from_arrays(
            [
                *self._keys(entry),
                pa.array(np.where(placed, finish, 0).astype(np.int16), mask=~placed),
                pa.array(np.where(coded, abnormal, 0).astype(np.int8), mask=~coded),
                pa.array(~np.isin(abnormal, NEVER_STARTED_CODES)),
                _nullable(entries.final_odds[entry]),
                _utc(usable),
            ],
            schema=LABEL_SCHEMA,
        )

    def _quinella_table(self, complete: Sequence[tuple[int, IntArray, RaceFeatures]]) -> pa.Table:
        minute = np.array([f.quinella_minute for _, _, f in complete], dtype=np.int64)
        return pa.Table.from_arrays(
            [
                pa.array([str(self._races.race_id[race]) for race, _, _ in complete], pa.string()),
                pc.if_else(pa.array(minute >= 0), _utc(np.maximum(minute, 0)), None),
                _lists([f.quinella_odds for _, _, f in complete], pa.float32()),
            ],
            schema=QUINELLA_SCHEMA,
        )

    def _combination_table(
        self, complete: Sequence[tuple[int, IntArray, RaceFeatures]], results: CombinationResults
    ) -> pa.Table:
        found: list[RaceCombinations] = []
        for race, runners, _ in complete:
            numbers = self._entries.number[runners].astype(np.int64)
            started = ~np.isin(self._entries.abnormal[runners], NEVER_STARTED_CODES)
            found.append(results.of_race(str(self._races.race_id[race]), numbers, started))
        return pa.Table.from_arrays(
            [
                pa.array([str(self._races.race_id[race]) for race, _, _ in complete], pa.string()),
                pa.array([item.payout_status for item in found], pa.string()),
                pa.array([item.unlisted_payouts for item in found], pa.int16()),
                _lists([item.final_quinella for item in found], pa.float32()),
                _lists([item.final_wide_low for item in found], pa.float32()),
                _lists([item.final_wide_high for item in found], pa.float32()),
                _lists([item.final_trio for item in found], pa.float32()),
                _lists([item.win_payouts for item in found], pa.float64()),
                _lists([item.quinella_payouts for item in found], pa.float64()),
                _lists([item.wide_payouts for item in found], pa.float64()),
                _lists([item.trio_payouts for item in found], pa.float64()),
            ],
            schema=COMBINATION_SCHEMA,
        )

    def _keys(self, entry: IntArray) -> list[pa.Array]:
        return [
            pa.array(self._races.race_id[self._entries.race[entry]], pa.string()),
            pa.array(self._entries.horse_id[entry], pa.string()),
        ]


def _hold(race_id: str, stage: str, reason: str) -> dict[str, str]:
    return {"race_id": race_id, "stage": stage, "reason": reason}


def validate_target_period(target_start: date, target_end: date) -> None:
    """Reject a period that the fixed rules cannot serve."""
    if target_start < FIRST_TARGET_DATE:
        raise ValueError(f"target_start must not be earlier than {FIRST_TARGET_DATE.isoformat()}")
    if target_start > target_end:
        raise ValueError("target_start must not be later than target_end")


def validate_quote_cutoff(minutes: int) -> None:
    """Reject a cutoff after freeze, or before the earliest publication the rules read."""
    if not FREEZE_OFFSET_MINUTES <= minutes <= max(QUOTE_LEADS):
        raise ValueError(
            f"quote_cutoff_minutes must be from {FREEZE_OFFSET_MINUTES} to {max(QUOTE_LEADS)}"
        )


def _joined(parts: Sequence[IntArray]) -> IntArray:
    return np.concatenate(parts) if parts else np.empty(0, dtype=np.int64)


def _nullable(values: npt.NDArray[np.float32] | FloatArray) -> pa.Array:
    return pa.array(values, mask=np.isnan(values))


def _lists(values: Sequence[FloatArray | None], kind: pa.DataType) -> pa.Array:
    """Return one list per race; NaN becomes null, and None a missing list."""
    ends = np.cumsum([0, *(0 if part is None else len(part) for part in values)])
    parts = [part for part in values if part is not None]
    flat = np.concatenate(parts) if parts else np.empty(0)
    absent = pa.array([part is None for part in values], pa.bool_())
    return pa.ListArray.from_arrays(
        pa.array(ends.astype(np.int32)), _nullable(flat).cast(kind), mask=absent
    )


def _utc(jst_minutes: IntArray) -> pa.Array:
    stamps = (jst_minutes - _JST_OFFSET_MINUTES) * _MICROSECONDS_PER_MINUTE
    return pa.array(stamps, pa.int64()).cast(TIMESTAMP)


def _array_sha256(values: FloatArray) -> str:
    return hashlib.sha256(np.ascontiguousarray(values, dtype="<f8").tobytes()).hexdigest()
