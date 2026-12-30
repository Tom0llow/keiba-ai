"""Decode raw nullable-string Arrow columns into typed, ordered arrays.

This is the only module of the package that knows pyarrow or a raw field encoding
(JV-Data 4.9.0.1). It performs no I/O.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from typing import cast

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.compute as pc

from make_features.asof_history.contract import (
    CENTRAL_VENUES,
    CONDITION_LEVELS,
    DIRT_TRACKS,
    FINAL_STATUS,
    GRADE_LEVELS,
    HISTORY_FIRST_YEAR,
    INTERMEDIATE_STATUS,
    JUMP_TRACKS,
    LAST_3F_RANGE,
    LEFT_TRACKS,
    LISTED_GRADES,
    LISTED_LEVEL,
    OPEN_CONDITION,
    RIGHT_TRACKS,
    RUNNER_SLOTS,
    STRAIGHT_TRACKS,
    TURF_TRACKS,
    WITHDRAWN_STATUSES,
)
from make_features.asof_history.history import BoolArray, FloatArray, IntArray

type TextArray = npt.NDArray[np.str_]

KEY_COLUMNS = ("idYear", "idMonthDay", "idJyoCD", "idKaiji", "idNichiji", "idRaceNum")
_CONDITIONS = tuple(f"JyokenInfoJyokenCD{i}" for i in range(5))
RACE_COLUMNS = (
    *KEY_COLUMNS,
    "headDataKubun",
    "headMakeDate",
    "HassoTime",
    "Kyori",
    "TrackCD",
    "CourseKubunCD",
    "GradeCD",
    "JyokenInfoSyubetuCD",
    "JyokenInfoJyuryoCD",
    *_CONDITIONS,
    "Honsyokin0",
    "HonsyokinBefore0",
    "TenkoBabaSibaBabaCD",
    "TenkoBabaDirtBabaCD",
)
ENTRY_COLUMNS = (
    *KEY_COLUMNS,
    "Umaban",
    "Wakuban",
    "KettoNum",
    "SexCD",
    "Barei",
    "TozaiCD",
    "ChokyosiCode",
    "BanusiCode",
    "Futan",
    "FutanBefore",
    "Blinker",
    "KisyuCode",
    "KisyuCodeBefore",
    "MinaraiCD",
    "MinaraiCDBefore",
    "IJyoCD",
    "KakuteiJyuni",
    "Time",
    "Jyuni1c",
    "Jyuni2c",
    "Jyuni3c",
    "Jyuni4c",
    "Odds",
    "HaronTimeL3",
)
PEDIGREE_COLUMNS = (
    "KettoNum",
    "BirthDate",
    "Ketto3Info0HansyokuNum",
    "Ketto3Info1HansyokuNum",
    "Ketto3Info4HansyokuNum",
    "BreederCode",
)
WORKOUT_KEY_COLUMNS = ("TresenKubun", "ChokyoDate", "KettoNum")

QUINELLA_PAIRS = tuple(
    (low, high) for low in range(1, RUNNER_SLOTS) for high in range(low + 1, RUNNER_SLOTS + 1)
)
PUBLICATION_COLUMNS = (*KEY_COLUMNS, "headDataKubun", "HappyoTime")
WIN_PLACE_COLUMNS = (
    *PUBLICATION_COLUMNS,
    *(
        f"{prefix}{slot}{suffix}"
        for slot in range(RUNNER_SLOTS)
        for prefix, suffix in (
            ("OddsTansyoInfo", "Umaban"),
            ("OddsTansyoInfo", "Odds"),
            ("OddsFukusyoInfo", "OddsLow"),
            ("OddsFukusyoInfo", "OddsHigh"),
        )
    ),
    "TotalHyosuTansyo",
    "TotalHyosuFukusyo",
    "TotalHyosuWakuren",
)
QUINELLA_COLUMNS = (
    *PUBLICATION_COLUMNS,
    *(
        f"OddsUmarenInfo{pair}{suffix}"
        for pair in range(len(QUINELLA_PAIRS))
        for suffix in ("Kumi", "Odds")
    ),
    "TotalHyosuUmaren",
)

_UNREGISTERED_HORSE = "0000000000"
TURF, DIRT, JUMP, OTHER_SURFACE = 0, 1, 2, 3
_EPOCH = np.datetime64("1970-01-01", "D")


def epoch_day(value: date) -> int:
    """Return the number of days since 1970-01-01."""
    return int((np.datetime64(value, "D") - _EPOCH).astype(np.int64))


@dataclass(frozen=True)
class RaceTable:
    """Hold one row per race in (race day, race_id) order."""

    race_id: TextArray
    day: IntArray
    year: IntArray
    month: IntArray
    start_minute: IntArray
    final: BoolArray
    made_day: IntArray
    venue: IntArray
    meeting: FloatArray
    meeting_day: FloatArray
    number: FloatArray
    distance: FloatArray
    track: FloatArray
    surface: IntArray
    turn: IntArray
    rail: IntArray
    race_type: FloatArray
    weight_rule: FloatArray
    class_level: FloatArray
    prize: FloatArray
    going: FloatArray

    def __len__(self) -> int:
        return len(self.race_id)


@dataclass(frozen=True)
class EntryTable:
    """Hold one row per horse on a card, ordered by race and horse number.

    ``race`` indexes the race table. Codes are non-negative; equal codes mean equal raw
    identifiers, and every missing parent shares one code. ``jockey`` and
    ``card_jockey`` share one coding. ``has_winner`` alone has one value per race: some
    row of its card finished first, even one that is left out of this table.
    ``without_number`` counts the rows left out because only the earlier entry list, and not
    the final card, names the horse.
    """

    race: IntArray
    horse_id: TextArray
    horse: IntArray
    number: FloatArray
    bracket: FloatArray
    sex: FloatArray
    age: FloatArray
    region: FloatArray
    trainer: IntArray
    owner: IntArray
    breeder: IntArray
    sire: IntArray
    dam: IntArray
    dam_sire: IntArray
    age_days: FloatArray
    blinker: FloatArray
    jockey: IntArray
    card_jockey: IntArray
    weight: FloatArray
    card_weight: FloatArray
    card_apprentice: FloatArray
    abnormal: FloatArray
    finish: FloatArray
    time: FloatArray
    corners: tuple[FloatArray, FloatArray, FloatArray, FloatArray]
    final_odds: FloatArray
    last3f: FloatArray
    has_winner: BoolArray
    without_number: int

    def __len__(self) -> int:
        return len(self.race)


@dataclass(frozen=True)
class WorkoutTable:
    """Hold the plausible sessions of one workout table; an unknown horse is -1."""

    horse: IntArray
    day: IntArray
    centre: IntArray
    total: FloatArray
    last: FloatArray


@dataclass(frozen=True)
class WinPlaceQuotes:
    """Hold O1 publications ordered by race and minute; column ``i`` is horse ``i + 1``.

    A win quote of zero means that nobody voted yet; a withdrawn or absent horse is
    missing. ``votes`` holds the win, place and bracket quinella totals.
    """

    race_id: TextArray
    minute: IntArray
    win: FloatArray
    place_low: FloatArray
    place_high: FloatArray
    votes: FloatArray
    slots_match: BoolArray

    def of_race(self, race_id: str) -> WinPlaceQuotes:
        """Return the publications of one race."""
        rows = _race_rows(self.race_id, race_id)
        return WinPlaceQuotes(
            self.race_id[rows],
            self.minute[rows],
            self.win[rows],
            self.place_low[rows],
            self.place_high[rows],
            self.votes[rows],
            self.slots_match[rows],
        )


@dataclass(frozen=True)
class QuinellaQuotes:
    """Hold O2 publications ordered by race and minute, in ``QUINELLA_PAIRS`` order."""

    race_id: TextArray
    minute: IntArray
    odds: FloatArray
    votes: FloatArray
    slots_match: BoolArray

    def of_race(self, race_id: str) -> QuinellaQuotes:
        """Return the publications of one race."""
        rows = _race_rows(self.race_id, race_id)
        return QuinellaQuotes(
            self.race_id[rows],
            self.minute[rows],
            self.odds[rows],
            self.votes[rows],
            self.slots_match[rows],
        )


def decode_publication_times(table: pa.Table) -> tuple[TextArray, IntArray, IntArray]:
    """Return the race, the minute and the source row of each usable publication.

    Only intermediate publications with a valid clock count; rows are ordered by race
    and minute, and rows of one minute keep their physical order.
    """
    race_id = race_identities(table)
    clock = _text(table, "HappyoTime")
    day = _days(pa.array(np.char.add(_prefix(race_id, 4), _prefix(clock, 4))), None)
    digits = parse_digits(table["HappyoTime"])
    complete = np.char.str_len(clock) == 8
    time = np.where(complete & np.isfinite(digits), digits, 0).astype(np.int64) % 10_000
    keep = complete & np.isfinite(digits) & (day != _MISSING_DAY)
    keep &= (time // 100 < 24) & (time % 100 < 60)
    keep &= _text(table, "headDataKubun") == INTERMEDIATE_STATUS
    minute = np.where(keep, day, 0) * 1440 + time // 100 * 60 + time % 100
    rows = np.flatnonzero(keep)
    rows = rows[np.lexsort((minute[rows], race_id[rows]))]
    return race_id[rows], minute[rows], rows


def decode_win_place(table: pa.Table) -> WinPlaceQuotes:
    """Decode every usable O1 publication."""
    race_id, minute, rows = decode_publication_times(table)
    table = table.take(pa.array(rows))
    numbers = _slots(table, "OddsTansyoInfo", "Umaban")
    low, high = (_slots(table, "OddsFukusyoInfo", name) / 10 for name in ("OddsLow", "OddsHigh"))
    return WinPlaceQuotes(
        race_id=race_id,
        minute=minute,
        win=_slots(table, "OddsTansyoInfo", "Odds") / 10,
        place_low=np.where(low > 0, low, np.nan),
        place_high=np.where(high > 0, high, np.nan),
        votes=np.stack(
            [
                _number(table, name)
                for name in ("TotalHyosuTansyo", "TotalHyosuFukusyo", "TotalHyosuWakuren")
            ],
            axis=1,
        ),
        slots_match=_same_or_missing(numbers, np.arange(1.0, RUNNER_SLOTS + 1)),
    )


def decode_quinella(table: pa.Table) -> QuinellaQuotes:
    """Decode every usable O2 publication."""
    race_id, minute, rows = decode_publication_times(table)
    table = table.take(pa.array(rows))
    pairs = range(len(QUINELLA_PAIRS))
    odds = np.stack([_number(table, f"OddsUmarenInfo{pair}Odds") for pair in pairs], axis=1) / 10
    names = np.stack([_number(table, f"OddsUmarenInfo{pair}Kumi") for pair in pairs], axis=1)
    expected = np.array([low * 100.0 + high for low, high in QUINELLA_PAIRS])
    return QuinellaQuotes(
        race_id=race_id,
        minute=minute,
        odds=np.where(odds > 0, odds, np.nan),
        votes=_number(table, "TotalHyosuUmaren"),
        slots_match=_same_or_missing(names, expected),
    )


def decode_races(table: pa.Table, *, card_days: Collection[date] = ()) -> RaceTable:
    """Decode central races that are final, or that are run on an explicit card day.

    A card-day race keeps its card fields only; ``final`` is false unless its result is
    already final, so no later calculation mistakes it for history.
    """
    race_id = race_identities(table)
    if len(set(race_id.tolist())) != len(race_id):
        raise ValueError("race rows must be unique by race key")
    day = _days(pc.utf8_slice_codeunits(pa.array(race_id), 0, 8), "race date")
    status = _text(table, "headDataKubun")
    central = np.isin(_text(table, "idJyoCD"), CENTRAL_VENUES)
    cards = np.isin(day, [epoch_day(value) for value in card_days])
    final = status == FINAL_STATUS
    keep = central & (final | (cards & ~np.isin(status, WITHDRAWN_STATUSES)))
    keep &= day >= epoch_day(date(HISTORY_FIRST_YEAR, 1, 1))
    order = np.flatnonzero(keep)
    order = order[np.lexsort((race_id[order], day[order]))]
    table = table.take(pa.array(order))
    race_id, day, final = race_id[order], day[order], final[order]

    dates = _EPOCH + day.astype("timedelta64[D]")
    year = dates.astype("datetime64[Y]").astype(np.int64) + 1970
    month = dates.astype("datetime64[M]").astype(np.int64) % 12 + 1
    track = _number(table, "TrackCD")
    surface = np.select(
        [_between(track, *span) for span in (TURF_TRACKS, DIRT_TRACKS, JUMP_TRACKS)],
        [TURF, DIRT, JUMP],
        OTHER_SURFACE,
    )
    turn = np.select(
        [np.isin(track, codes) for codes in (STRAIGHT_TRACKS, LEFT_TRACKS, RIGHT_TRACKS)],
        [0, 1, 2],
        3,
    )
    before = _number(table, "HonsyokinBefore0")
    conditions = np.stack([np.nan_to_num(_number(table, name)) for name in _CONDITIONS])
    going = np.where(
        surface == DIRT,
        _number(table, "TenkoBabaDirtBabaCD"),
        _number(table, "TenkoBabaSibaBabaCD"),
    )
    return RaceTable(
        race_id=race_id,
        day=day,
        year=year,
        month=month,
        start_minute=_start_minutes(day, _number(table, "HassoTime")),
        final=final,
        made_day=_days(table["headMakeDate"], None),
        venue=_number(table, "idJyoCD").astype(np.int64),
        meeting=_number(table, "idKaiji"),
        meeting_day=_number(table, "idNichiji"),
        number=_number(table, "idRaceNum"),
        distance=_number(table, "Kyori"),
        track=track,
        surface=surface.astype(np.int64),
        turn=turn.astype(np.int64),
        rail=encode([_text(table, "CourseKubunCD")])[0],
        race_type=_number(table, "JyokenInfoSyubetuCD"),
        weight_rule=_number(table, "JyokenInfoJyuryoCD"),
        class_level=_class_levels(_text(table, "GradeCD"), conditions.max(axis=0)),
        prize=np.where(before > 0, before, _number(table, "Honsyokin0")),
        going=np.where(final, going, np.nan),
    )


@dataclass(frozen=True)
class UnusedRaces:
    """Name the central races that a labeled build cannot use, so that none vanishes.

    ``without_result`` and ``jumps_without_result`` have no final result yet; a race of
    unknown track counts as the former. ``cancelled`` counts the races never decided.
    """

    without_result: tuple[str, ...]
    jumps_without_result: tuple[str, ...]
    cancelled: int


def find_unused_races(table: pa.Table) -> UnusedRaces:
    """List the central races that ``decode_races`` leaves out of a labeled build."""
    race_id = race_identities(table)
    status = _text(table, "headDataKubun")
    central = np.isin(_text(table, "idJyoCD"), CENTRAL_VENUES)
    withdrawn = np.isin(status, WITHDRAWN_STATUSES)
    waiting = central & ~withdrawn & (status != FINAL_STATUS)
    jump = _between(_number(table, "TrackCD"), *JUMP_TRACKS)
    return UnusedRaces(
        tuple(sorted(race_id[waiting & ~jump].tolist())),
        tuple(sorted(race_id[waiting & jump].tolist())),
        int(np.count_nonzero(central & withdrawn)),
    )


def decode_entries(table: pa.Table, pedigree: pa.Table, races: RaceTable) -> EntryTable:
    """Decode the cards of the given races, joined with parents and birth dates.

    A row without a permanent horse number is left out. If that horse is on sale, the
    freeze step then holds the race, because its number is not on the card. If it won, the
    race still counts as decided, so that the starts of the other horses are not lost.

    The entry list comes two days before the card and gives no horse numbers. A horse that
    is on the list only keeps its row next to the numbered card, so a row without a number
    is left out once its race has a numbered one. A race without any number keeps its rows,
    and the freeze step holds it.
    """
    identity = race_identities(table)
    position = _index_in(pa.array(identity), races.race_id)
    first_places = position[(position >= 0) & (_number(table, "KakuteiJyuni") == 1)]
    number = _number(table, "Umaban")
    named = ~np.isin(_text(table, "KettoNum"), ("", _UNREGISTERED_HORSE))
    of_race, numbered = position >= 0, number >= 1
    has_card = np.bincount(position[of_race & numbered], minlength=len(races)) > 0
    listed_only = np.zeros(len(position), dtype=np.bool_)
    listed_only[of_race] = ~numbered[of_race] & has_card[position[of_race]]
    order = np.flatnonzero(of_race & named & ~listed_only)
    order = order[np.lexsort((number[order], position[order]))]
    table, race, number = table.take(pa.array(order)), position[order], number[order]
    final = races.final[race]

    horse_id = _text(table, "KettoNum")
    horse = encode([horse_id])[0]
    if len(np.unique(race * (int(horse.max(initial=0)) + 1) + horse)) != len(horse):
        raise ValueError("entry rows must be unique by race and horse")

    changed = _text(table, "KisyuCodeBefore")
    jockey = _text(table, "KisyuCode")
    was_changed = (changed != "") & (changed != "00000") & (changed != jockey)
    jockey_code, card_jockey = encode([jockey, np.where(was_changed, changed, jockey)])
    weight = _number(table, "Futan") / 10
    before = _number(table, "FutanBefore") / 10
    parents = _join_pedigree(pedigree, horse_id)
    born = _days(pa.array(parents["BirthDate"]), None)
    birth_known = born != _MISSING_DAY

    def result(values: FloatArray) -> FloatArray:
        return np.where(final, values, np.nan)

    clock = _number(table, "Time")
    odds = _number(table, "Odds") / 10
    last3f = _number(table, "HaronTimeL3") / 10
    first, second, third, fourth = (
        result(_number(table, f"Jyuni{corner}c")) for corner in range(1, 5)
    )
    return EntryTable(
        race=race,
        horse_id=horse_id,
        horse=horse,
        number=number,
        bracket=_number(table, "Wakuban"),
        sex=_number(table, "SexCD"),
        age=_number(table, "Barei"),
        region=_number(table, "TozaiCD"),
        trainer=encode([_text(table, "ChokyosiCode")])[0],
        owner=encode([_text(table, "BanusiCode")])[0],
        breeder=encode([parents["BreederCode"]])[0],
        sire=encode([parents["Ketto3Info0HansyokuNum"]])[0],
        dam=encode([parents["Ketto3Info1HansyokuNum"]])[0],
        dam_sire=encode([parents["Ketto3Info4HansyokuNum"]])[0],
        age_days=np.where(birth_known, races.day[race] - born, np.nan),
        blinker=_number(table, "Blinker"),
        jockey=jockey_code,
        card_jockey=card_jockey,
        weight=weight,
        card_weight=np.where(before > 0, before, weight),
        card_apprentice=np.where(
            was_changed, _number(table, "MinaraiCDBefore"), _number(table, "MinaraiCD")
        ),
        abnormal=result(_number(table, "IJyoCD")),
        finish=result(_number(table, "KakuteiJyuni")),
        time=result(np.where(clock > 0, clock // 1000 * 60 + clock % 1000 / 10, np.nan)),
        corners=(first, second, third, fourth),
        final_odds=result(np.where(odds > 0, odds, np.nan)),
        last3f=result(
            np.where((last3f > LAST_3F_RANGE[0]) & (last3f < LAST_3F_RANGE[1]), last3f, np.nan)
        ),
        has_winner=np.bincount(first_places, minlength=len(races)) > 0,
        without_number=int(np.count_nonzero(listed_only)),
    )


def decode_workouts(
    table: pa.Table,
    *,
    total_column: str,
    last_column: str,
    total_range: tuple[float, float],
    last_range: tuple[float, float],
    entries: EntryTable,
) -> WorkoutTable:
    """Decode the sessions whose two times are plausible, for every horse."""
    total = _number(table, total_column) / 10
    last = _number(table, last_column) / 10
    day = _days(table["ChokyoDate"], None)
    keep = (total > total_range[0]) & (total < total_range[1])
    keep &= (last > last_range[0]) & (last < last_range[1]) & (day != _MISSING_DAY)
    horses, first = np.unique(entries.horse_id, return_index=True)
    position = _index_in(pc.utf8_trim_whitespace(table["KettoNum"]), horses)[keep]
    horse = np.full(len(position), -1, dtype=np.int64)
    known = position >= 0
    horse[known] = entries.horse[first[position[known]]]
    centre = pc.fill_null(table["TresenKubun"], "").combine_chunks().dictionary_encode()
    return WorkoutTable(
        horse=horse,
        day=day[keep],
        centre=centre.indices.to_numpy(zero_copy_only=False).astype(np.int64)[keep],
        total=total[keep],
        last=last[keep],
    )


def race_identities(table: pa.Table) -> TextArray:
    """Join the six key columns into complete 16-digit race identifiers."""
    joined = pc.binary_join_element_wise(*(table[name] for name in KEY_COLUMNS), "")
    if (
        joined.null_count
        or not pc.all(pc.match_substring_regex(joined, "^[0-9]{16}$"), min_count=0).as_py()
    ):
        raise ValueError("a complete 16-digit race key is required")
    return np.asarray(joined.to_pylist(), dtype="<U16")


def encode(columns: list[TextArray]) -> list[IntArray]:
    """Code equal strings equally across the given columns."""
    if not columns:
        return []
    values = pa.concat_arrays([pa.array(column, type=pa.string()) for column in columns])
    codes = values.dictionary_encode().indices.to_numpy(zero_copy_only=False).astype(np.int64)
    bounds = np.cumsum([len(column) for column in columns])[:-1]
    return [cast(IntArray, part) for part in np.split(codes, bounds)]


_MISSING_DAY = int(np.iinfo(np.int64).min)


def _text(table: pa.Table, name: str) -> TextArray:
    trimmed = pc.fill_null(pc.utf8_trim_whitespace(table[name]), "")
    values = trimmed.to_pylist()
    return np.asarray(values, dtype=np.str_) if values else np.empty(0, dtype="<U1")


def _number(table: pa.Table, name: str) -> FloatArray:
    return parse_digits(table[name])


def parse_digits(column: pa.ChunkedArray) -> FloatArray:
    """Read digit-only text as numbers; blanks and special marks are missing."""
    trimmed = pc.utf8_trim_whitespace(column)
    digits = pc.if_else(pc.match_substring_regex(trimmed, "^[0-9]+$"), trimmed, None)
    values = pc.cast(digits, pa.float64())
    if isinstance(values, pa.ChunkedArray):
        values = values.combine_chunks()
    return cast(FloatArray, np.array(values.to_numpy(zero_copy_only=False), dtype=np.float64))


def _days(column: pa.ChunkedArray | pa.Array, required: str | None) -> IntArray:
    """Return days since 1970 of YYYYMMDD text; an impossible date is missing."""
    values = pc.fill_null(column, "")
    if isinstance(values, pa.ChunkedArray):
        values = values.combine_chunks()
    encoded = values.dictionary_encode()
    # Few distinct dates occur, so each is checked against the calendar once.
    known = np.array([_calendar_day(text) for text in encoded.dictionary.to_pylist()], np.int64)
    if required is not None and np.any(known == _MISSING_DAY):
        raise ValueError(f"{required} must be YYYYMMDD")
    codes = encoded.indices.to_numpy(zero_copy_only=False)
    return known[codes] if len(codes) else np.empty(0, dtype=np.int64)


def _calendar_day(text: str) -> int:
    if len(text) != 8 or not (text.isascii() and text.isdigit()):
        return _MISSING_DAY
    try:
        return epoch_day(date(int(text[:4]), int(text[4:6]), int(text[6:])))
    except ValueError:
        return _MISSING_DAY


def _index_in(column: pa.ChunkedArray | pa.Array, vocabulary: TextArray) -> IntArray:
    """Return the position of each value in a unique vocabulary, or -1."""
    found = pc.fill_null(pc.index_in(column, value_set=pa.array(vocabulary, pa.string())), -1)
    if isinstance(found, pa.ChunkedArray):
        found = found.combine_chunks()
    return cast(IntArray, np.array(found.to_numpy(zero_copy_only=False), dtype=np.int64))


def _race_rows(ordered: TextArray, race_id: str) -> slice:
    return slice(
        int(np.searchsorted(ordered, race_id, side="left")),
        int(np.searchsorted(ordered, race_id, side="right")),
    )


def _slots(table: pa.Table, prefix: str, suffix: str) -> FloatArray:
    return np.stack(
        [_number(table, f"{prefix}{slot}{suffix}") for slot in range(RUNNER_SLOTS)], axis=1
    )


def _same_or_missing(values: FloatArray, expected: FloatArray) -> BoolArray:
    return cast(BoolArray, (np.isnan(values) | (values == expected) | (values == 0)).all(axis=1))


def _prefix(values: TextArray, length: int) -> TextArray:
    return cast(TextArray, values.astype(f"<U{length}"))


def _start_minutes(day: IntArray, clock: FloatArray) -> IntArray:
    """Return minutes since 1970 in JST wall time, or -1 for a missing start time."""
    known = np.isfinite(clock) & (clock > 0)
    value = np.where(known, clock, 0).astype(np.int64)
    known &= (value // 100 < 24) & (value % 100 < 60)
    return np.where(known, day * 1440 + value // 100 * 60 + value % 100, -1)


def _class_levels(grade: TextArray, condition: FloatArray) -> FloatArray:
    listed = np.isin(grade, LISTED_GRADES) & (condition >= OPEN_CONDITION)
    return np.select(
        [
            *(grade == code for code, _ in GRADE_LEVELS),
            listed,
            *(condition == code for code, _ in CONDITION_LEVELS),
        ],
        [
            *(level for _, level in GRADE_LEVELS),
            LISTED_LEVEL,
            *(level for _, level in CONDITION_LEVELS),
        ],
        np.nan,
    )


def _join_pedigree(pedigree: pa.Table, horse_id: TextArray) -> dict[str, TextArray]:
    names = _text(pedigree, "KettoNum")
    if len(np.unique(names)) != len(names):
        raise ValueError("pedigree rows must be unique by KettoNum")
    position = _index_in(pa.array(horse_id, pa.string()), names)
    known = position >= 0
    joined: dict[str, TextArray] = {}
    for name in PEDIGREE_COLUMNS[1:]:
        values = np.full(len(horse_id), "", dtype="<U16")
        values[known] = _text(pedigree, name)[position[known]]
        joined[name] = values
    return joined


def _between(values: FloatArray, low: float, high: float) -> BoolArray:
    return (values >= low) & (values <= high)
