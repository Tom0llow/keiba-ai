"""Build a small, deterministic raw world for the as-of history features."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from make_features.asof_history import contract, source

O1 = "ARCHIVE_O1_ODDS_TANFUKUWAKU"
O2 = "ARCHIVE_O2_ODDS_UMAREN"
TARGET_DAY = date(2005, 3, 5)
# A target-period day that also has a jump race, which must never become a target.
JUMP_TARGET_DAY = date(2005, 2, 19)
SNAPSHOT = "0" * 32


@dataclass(frozen=True)
class RawRace:
    """Hold one race's raw RA row, SE rows and publications."""

    ra: dict[str, str | None]
    se: tuple[dict[str, str | None], ...]
    o1: tuple[dict[str, str | None], ...] = ()
    o2: tuple[dict[str, str | None], ...] = ()

    @property
    def race_id(self) -> str:
        return "".join(str(self.ra[name]) for name in source.KEY_COLUMNS)

    @property
    def day(self) -> date:
        return datetime.strptime(self.race_id[:8], "%Y%m%d").date()

    def with_ra(self, **values: str | None) -> RawRace:
        """Return the race with changed race columns."""
        return replace(self, ra={**self.ra, **values})

    def with_entry(self, number: int, **values: str | None) -> RawRace:
        """Return the race with changed columns of one horse number."""
        return replace(
            self,
            se=tuple(
                {**row, **values} if row["Umaban"] == f"{number:02d}" else row for row in self.se
            ),
        )


@dataclass(frozen=True)
class RawWorld:
    """Hold every raw row of a snapshot; tables are built on demand."""

    races: tuple[RawRace, ...]
    um: tuple[dict[str, str | None], ...]
    hc: tuple[dict[str, str | None], ...] = field(default=())
    wc: tuple[dict[str, str | None], ...] = field(default=())

    def race(self, day: date, number: int = 1) -> RawRace:
        """Return one race of a day."""
        stamp = day.strftime("%Y%m%d")
        return next(
            race
            for race in self.races
            if race.race_id[:8] == stamp and race.race_id[-2:] == f"{number:02d}"
        )

    def replacing(self, *races: RawRace) -> RawWorld:
        """Return the world with the given races replaced by key, or added."""
        changed = {race.race_id: race for race in races}
        kept = tuple(changed.pop(race.race_id, race) for race in self.races)
        return replace(self, races=(*kept, *changed.values()))

    def tables(self) -> dict[str, pa.Table]:
        """Return the raw tables as nullable-string Arrow tables."""
        hill, wood = contract.WORKOUTS
        return {
            "NL_RA_RACE": _table([race.ra for race in self.races], source.RACE_COLUMNS),
            "NL_SE_RACE_UMA": _table(
                [row for race in self.races for row in race.se], source.ENTRY_COLUMNS
            ),
            "NL_UM_UMA": _table(self.um, source.PEDIGREE_COLUMNS),
            hill.table: _table(self.hc, _workout_columns(hill)),
            wood.table: _table(self.wc, _workout_columns(wood)),
            O1: _table([row for race in self.races for row in race.o1], source.WIN_PLACE_COLUMNS),
            O2: _table([row for race in self.races for row in race.o2], source.QUINELLA_COLUMNS),
        }

    def write(self, processed_root: Path) -> str:
        """Write one complete snapshot below ``processed_root`` and return its id."""
        directory = processed_root / "snapshots" / SNAPSHOT
        directory.mkdir(parents=True)
        for name, table in self.tables().items():
            pq.write_table(table, directory / f"{name}.parquet")
        return SNAPSHOT


def raw_race(
    day: date,
    number: int = 1,
    *,
    horses: Sequence[str],
    finishes: Sequence[int],
    odds: Sequence[float],
    seconds: Sequence[float] | None = None,
    jockeys: Sequence[str] | None = None,
    trainers: Sequence[str] | None = None,
    distance: int = 1600,
    track: str = "11",
    venue: str = "05",
    clock: str = "1500",
) -> RawRace:
    """Return one finished race; horse number ``i + 1`` belongs to ``horses[i]``."""
    size = len(horses)
    key: dict[str, str | None] = {
        "idYear": f"{day.year}",
        "idMonthDay": day.strftime("%m%d"),
        "idJyoCD": venue,
        "idKaiji": "01",
        "idNichiji": "02",
        "idRaceNum": f"{number:02d}",
    }
    ra: dict[str, str | None] = {
        **key,
        "headDataKubun": "7",
        "headMakeDate": (day + timedelta(days=2)).strftime("%Y%m%d"),
        "HassoTime": clock,
        "Kyori": f"{distance}",
        "TrackCD": track,
        "CourseKubunCD": "A ",
        "GradeCD": " ",
        "JyokenInfoSyubetuCD": "13",
        "JyokenInfoJyuryoCD": "3",
        **{f"JyokenInfoJyokenCD{i}": "005" if i == 2 else "000" for i in range(5)},
        "Honsyokin0": "00050000",
        "HonsyokinBefore0": "00000000",
        "TenkoBabaSibaBabaCD": "1",
        "TenkoBabaDirtBabaCD": "0",
    }
    times = seconds or [94.0 + 0.3 * (finish - 1) for finish in finishes]
    se = []
    for index, horse in enumerate(horses):
        tenths = round(times[index] * 10)
        corner = f"{(finishes[index] + index) % size + 1:02d}"
        se.append(
            {
                **key,
                "Umaban": f"{index + 1:02d}",
                "Wakuban": f"{index // 2 + 1}",
                "KettoNum": horse,
                "SexCD": f"{index % 3 + 1}",
                "Barei": "04",
                "TozaiCD": f"{index % 2 + 1}",
                "ChokyosiCode": trainers[index] if trainers else f"T{index % 5:04d}",
                "BanusiCode": f"W{index % 4:05d}",
                "Futan": "550",
                "FutanBefore": "000",
                "Blinker": "0",
                "KisyuCode": jockeys[index] if jockeys else f"J{(index + number) % 9:04d}",
                "KisyuCodeBefore": "00000",
                "MinaraiCD": "0",
                "MinaraiCDBefore": "0",
                "IJyoCD": "0",
                "KakuteiJyuni": f"{finishes[index]:02d}",
                "Time": f"{tenths // 600}{tenths % 600:03d}",
                "Jyuni1c": "00",
                "Jyuni2c": corner,
                "Jyuni3c": corner,
                "Jyuni4c": corner,
                "Odds": f"{round(odds[index] * 10):04d}",
                "HaronTimeL3": f"{350 + 2 * finishes[index]}",
            }
        )
    race = RawRace(ra, tuple(se))
    return replace(
        race,
        o1=tuple(
            win_place_row(race, lead, [price * (1 + lead / 1000) for price in odds])
            for lead in (300, 120, 60, 30, 20, 10, 5, 1)
        ),
        o2=tuple(
            quinella_row(race, lead, [price * (1 + lead / 900) for price in odds])
            for lead in (300, 120, 30, 5, 1)
        ),
    )


def win_place_row(
    race: RawRace, lead: int, odds: Sequence[float | None], **values: str | None
) -> dict[str, str | None]:
    """Return one O1 publication ``lead`` minutes before the start; None is withdrawn."""
    row = _publication(race, lead)
    for slot in range(contract.RUNNER_SLOTS):
        price = odds[slot] if slot < len(odds) else None
        listed = slot < len(odds)
        row[f"OddsTansyoInfo{slot}Umaban"] = f"{slot + 1:02d}" if listed else ""
        missing = "----" if listed else ""
        row[f"OddsTansyoInfo{slot}Odds"] = missing if price is None else f"{round(price * 10):04d}"
        low = missing if price is None else f"{round(max(price * 3, 11)):04d}"
        high = missing if price is None else f"{round(max(price * 5, 12)):04d}"
        row[f"OddsFukusyoInfo{slot}OddsLow"] = low
        row[f"OddsFukusyoInfo{slot}OddsHigh"] = high
    votes = 1_000_000 - 2_000 * lead
    row.update(
        TotalHyosuTansyo=f"{votes:011d}",
        TotalHyosuFukusyo=f"{votes // 2:011d}",
        TotalHyosuWakuren=f"{votes // 4:011d}",
    )
    return {**row, **values}


def quinella_row(race: RawRace, lead: int, odds: Sequence[float]) -> dict[str, str | None]:
    """Return one O2 publication whose prices follow the win odds."""
    row = _publication(race, lead)
    for pair, (low, high) in enumerate(source.QUINELLA_PAIRS):
        listed = high <= len(odds)
        price = odds[low - 1] * odds[high - 1] / 2 if listed else 0.0
        row[f"OddsUmarenInfo{pair}Kumi"] = f"{low:02d}{high:02d}"
        row[f"OddsUmarenInfo{pair}Odds"] = f"{round(price * 10):06d}" if listed else ""
    row["TotalHyosuUmaren"] = f"{3_000_000 - 5_000 * lead:011d}"
    return row


def small_world() -> RawWorld:
    """Return races from 1997 to the target day that touch every calculation rule.

    History holds jump, young, graded and heavy-going races, scratched, stopped, demoted
    and tied horses, late card changes and two training centres. The flat races from
    February 2005, which serve as targets, have complete fields of 9 and 8 runners.
    """
    rng = np.random.default_rng(20261225)
    horses = [f"20010{index:05d}" for index in range(1, 25)]
    races: list[RawRace] = []
    for day in _race_days():
        for number in (1, 2, 5):
            jump = number == 5
            if jump and len(races) % 5 and day != JUMP_TARGET_DAY:
                continue
            races.append(_random_race(day, number, horses, len(races), rng, jump=jump))
    um: tuple[dict[str, str | None], ...] = tuple(
        {
            "KettoNum": horse,
            "BirthDate": f"2001{index % 6 + 1:02d}10",
            "Ketto3Info0HansyokuNum": f"S{index % 5:09d}",
            "Ketto3Info1HansyokuNum": f"D{index:09d}",
            "Ketto3Info4HansyokuNum": f"M{index % 4:09d}",
            "BreederCode": f"B{index % 3:07d}",
        }
        for index, horse in enumerate(horses)
    )
    hill, wood = contract.WORKOUTS
    hc, wc = [], []
    for step in range(0, (TARGET_DAY - date(2004, 1, 1)).days, 3):
        session = date(2004, 1, 1) + timedelta(days=step)
        for index, horse in enumerate(horses):
            centre = index % 2
            if (index + step) % 4 < 2:
                total, last = rng.uniform(50, 58) + 2 * centre, rng.uniform(12, 14)
                hc.append(workout_row(hill, session, horse, total, last, str(centre)))
            if (index + step) % 5 < 2:
                total, last = rng.uniform(64, 72) + 2 * centre, rng.uniform(11.5, 13)
                wc.append(workout_row(wood, session, horse, total, last, str(centre)))
    return RawWorld(tuple(races), um, tuple(hc), tuple(wc))


def _race_days() -> list[date]:
    """Return one day before the history starts, then Saturdays, weekly from 2004."""
    days, day = [date(1997, 12, 20)], date(1999, 10, 2)
    while day <= TARGET_DAY:
        days.append(day)
        day += timedelta(days=7 if day >= date(2004, 1, 3) else 21)
    return days


# Classes as (condition code, grade code), from maiden races to grade 1.
_CLASSES = (
    ("701", " "),
    ("005", " "),
    ("999", "C"),
    ("010", " "),
    ("999", " "),
    ("016", " "),
    ("999", "L"),
    ("703", " "),
    ("999", "B"),
    ("999", "A"),
    ("000", " "),
)


def _random_race(
    day: date,
    number: int,
    horses: Sequence[str],
    index: int,
    rng: np.random.Generator,
    *,
    jump: bool,
) -> RawRace:
    size = 9 if number == 1 else 8
    ability = np.linspace(-1.2, 1.2, len(horses))
    chosen = rng.choice(len(horses), size=size, replace=False)
    form = ability[chosen] + rng.normal(0, 0.8, size)
    order = np.argsort(-form)
    finishes = np.empty(size, dtype=np.int64)
    finishes[order] = np.arange(1, size + 1)
    strength = np.exp(ability[chosen])
    level, going, age = index % len(_CLASSES), (1, 1, 2, 4)[index % 4], 11 + index % 3
    pace = 200.0 if jump else (94.0 if number == 1 else 71.0)
    slow = going - 1 if number == 1 else 4 - going
    pace += 1.2 * slow - 0.15 * level + 0.8 * (13 - age) - 0.1 * (day.year - 2000)
    names = [horses[position] for position in chosen]
    if day >= date(2005, 2, 1) and not jump:
        # Two newcomers per race number alternate, so targets hold debuts and second starts.
        names[-1] = f"20020{number:03d}{(day - date(2005, 2, 5)).days // 7 % 2:02d}"
    race = raw_race(
        day,
        number,
        horses=names,
        finishes=finishes.tolist(),
        odds=np.clip(0.8 * strength.sum() / strength, 1.1, 300).round(1).tolist(),
        seconds=(pace + form.max() - form).round(1).tolist(),
        jockeys=[f"J{int(code):04d}" for code in rng.integers(0, 12, size)],
        trainers=[f"T{position % 7:04d}" for position in chosen],
        distance=2880 if jump else (1600 if number == 1 else 1200),
        track="54" if jump else ("11" if number == 1 else "24"),
        venue="05" if day.month % 2 else "09",
        clock={1: "1500", 2: "1540", 5: "1430"}[number],
    )
    condition, grade = _CLASSES[level]
    race = race.with_ra(
        JyokenInfoJyokenCD2=condition,
        GradeCD=grade,
        JyokenInfoSyubetuCD=str(age),
        JyokenInfoJyuryoCD=str(index % 4 + 1),
        TenkoBabaSibaBabaCD=str(going),
        TenkoBabaDirtBabaCD=str(5 - going),
        Honsyokin0=f"{50_000 + 10_000 * (index % 5):08d}",
        idKaiji=f"{index % 3 + 1:02d}",
        idNichiji=f"{index % 8 + 1:02d}",
        CourseKubunCD=("A ", "B ")[index % 2],
    )
    # Each horse keeps its running style, so that some runners are expected in front.
    style = np.argsort(np.argsort(chosen * 7 % len(horses) + rng.normal(0, 2, size))) + 1
    entries = [
        {
            **_varied_entry(row, race, rng),
            **{f"Jyuni{corner}c": f"{place:02d}" for corner in (2, 3, 4)},
        }
        for row, place in zip(race.se, style.tolist(), strict=True)
    ]
    if day < date(2005, 2, 1):
        entries = [_eventful_entry(row, rng) for row in entries]
    if day < date(2005, 1, 1):
        return RawRace(race.ra, tuple(entries))
    key = {name: race.ra[name] for name in source.KEY_COLUMNS}
    pool = 1 + index % 7 / 10

    def publication(row: Mapping[str, str | None]) -> dict[str, str | None]:
        votes = {
            name: f"{round(int(str(value)) * pool):011d}"
            for name, value in row.items()
            if name.startswith("TotalHyosu")
        }
        return {**row, **key, **votes}

    return RawRace(
        race.ra,
        tuple(entries),
        tuple(publication(row) for row in race.o1),
        tuple(publication(row) for row in race.o2),
    )


def _varied_entry(
    row: Mapping[str, str | None], race: RawRace, rng: np.random.Generator
) -> dict[str, str | None]:
    return {
        **row,
        **{name: race.ra[name] for name in source.KEY_COLUMNS},
        "Futan": f"{530 + 10 * int(rng.integers(0, 5))}",
        "Blinker": str(int(rng.integers(0, 2))),
        "MinaraiCD": str(int(rng.integers(0, 4))),
        "Barei": f"{int(rng.integers(3, 8)):02d}",
        "HaronTimeL3": f"{int(rng.integers(330, 400))}",
    }


def _eventful_entry(
    row: Mapping[str, str | None], rng: np.random.Generator
) -> dict[str, str | None]:
    """Let a horse scratch, stop, be demoted, tie, change jockey or lose its clock.

    The winner only changes its card, so every final race keeps a winner.
    """
    unplaced: dict[str, str | None] = {"KakuteiJyuni": "00", "Time": "0000", "HaronTimeL3": "000"}
    events: tuple[dict[str, str | None], ...] = (
        {**unplaced, "IJyoCD": "1", "Odds": "0000"},
        {**unplaced, "IJyoCD": "3"},
        {**unplaced, "IJyoCD": "4"},
        {"IJyoCD": "7", "KakuteiJyuni": "08"},
        {"KakuteiJyuni": "03"},
        {"KisyuCodeBefore": "J0011", "FutanBefore": "520", "MinaraiCDBefore": "1"},
        {"HaronTimeL3": "720"},
        {"HaronTimeL3": "270"},
    )
    event = int(rng.integers(0, 3 * len(events)))
    if row["KakuteiJyuni"] == "01" and event < 5:
        return dict(row)
    return {**row, **(events[event] if event < len(events) else {})}


def workout_row(
    spec: contract.WorkoutSpec, day: date, horse: str, total: float, last: float, centre: str = "0"
) -> dict[str, str | None]:
    """Return one workout session."""
    return {
        "TresenKubun": centre,
        "ChokyoDate": day.strftime("%Y%m%d"),
        "KettoNum": horse,
        spec.total_column: f"{round(total * 10):04d}",
        spec.last_column: f"{round(last * 10):03d}",
    }


def decoded(
    world: RawWorld, *, card_days: Sequence[date] = ()
) -> tuple[source.RaceTable, source.EntryTable, dict[str, source.WorkoutTable]]:
    """Decode the races, entries and workouts of a world."""
    tables = world.tables()
    races = source.decode_races(tables["NL_RA_RACE"], card_days=card_days)
    entries = source.decode_entries(tables["NL_SE_RACE_UMA"], tables["NL_UM_UMA"], races)
    return (
        races,
        entries,
        {
            spec.tag: source.decode_workouts(
                tables[spec.table],
                total_column=spec.total_column,
                last_column=spec.last_column,
                total_range=contract.WORKOUT_TOTAL_RANGE,
                last_range=contract.WORKOUT_LAST_RANGE,
                entries=entries,
            )
            for spec in contract.WORKOUTS
        },
    )


def quotes(race: RawRace) -> tuple[source.WinPlaceQuotes, source.QuinellaQuotes]:
    """Decode the publications of one race."""
    return (
        source.decode_win_place(_table(race.o1, source.WIN_PLACE_COLUMNS)),
        source.decode_quinella(_table(race.o2, source.QUINELLA_COLUMNS)),
    )


def _publication(race: RawRace, lead: int) -> dict[str, str | None]:
    start = datetime.strptime(race.race_id[:8] + str(race.ra["HassoTime"]), "%Y%m%d%H%M")
    return {
        **{name: race.ra[name] for name in source.KEY_COLUMNS},
        "headDataKubun": "1",
        "HappyoTime": (start - timedelta(minutes=lead)).strftime("%m%d%H%M"),
    }


def _workout_columns(spec: contract.WorkoutSpec) -> tuple[str, ...]:
    return (*source.WORKOUT_KEY_COLUMNS, spec.total_column, spec.last_column)


def _table(rows: Sequence[Mapping[str, str | None]], columns: Sequence[str]) -> pa.Table:
    return pa.table(
        {name: pa.array([row.get(name) for row in rows], pa.string()) for name in columns}
    )
