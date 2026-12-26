"""Tests for the values that describe a finished start."""

from dataclasses import replace
from datetime import date

import numpy as np
import pytest

from make_features.asof_history.outcomes import Outcomes, decided_races, describe_starts
from make_features.asof_history.source import DIRT, TURF, EntryTable, RaceTable
from tests.asof_fixtures import RawWorld, decoded, raw_race, small_world

EXTRA_DAY = date(2005, 3, 6)
HORSES = [f"200109000{index}" for index in range(1, 6)]


@pytest.fixture(scope="module")
def world() -> RawWorld:
    return small_world()


def _describe(world: RawWorld) -> tuple[RaceTable, EntryTable, Outcomes]:
    races, entries, _ = decoded(world)
    return races, entries, describe_starts(races, entries)


def _of_race(races: RaceTable, entries: EntryTable, race_id: str) -> np.ndarray:
    return np.flatnonzero(races.race_id[entries.race] == race_id)


def test_scratched_stopped_and_dead_heat_horses(world: RawWorld) -> None:
    race = raw_race(EXTRA_DAY, horses=HORSES, finishes=[1, 1, 3, 4, 5], odds=[2, 3, 5, 9, 20])
    race = race.with_entry(4, IJyoCD="4", KakuteiJyuni="00", Time="0000")
    race = race.with_entry(5, IJyoCD="1", KakuteiJyuni="00", Time="0000", Odds="0000")
    races, entries, outcomes = _describe(world.replacing(race))
    rows = _of_race(races, entries, race.race_id)

    assert outcomes.started[rows].tolist() == [True, True, True, True, False]
    assert outcomes.finished[rows].tolist() == [True, True, True, False, False]
    np.testing.assert_array_equal(outcomes.values["win"][rows], [1, 1, 0, 0, np.nan])
    np.testing.assert_array_equal(outcomes.values["plc"][rows], [1, 1, 1, 0, np.nan])
    assert np.isnan(outcomes.values["perf"][rows[3:]]).all()
    # The stopped horse keeps its early position; the card size counts every horse.
    assert np.isfinite(outcomes.values["early"][rows[3]])
    np.testing.assert_allclose(outcomes.values["frank"][rows[:3]], [0, 0, 0.5])
    share = np.exp(outcomes.values["lfq"][rows[:4]])
    assert share.sum() == pytest.approx(1)


def test_a_final_race_without_a_winner_is_not_history(world: RawWorld) -> None:
    race = raw_race(EXTRA_DAY, horses=HORSES, finishes=[1, 2, 3, 4, 5], odds=[2, 3, 5, 9, 20])
    for number in range(1, 6):
        race = race.with_entry(number, KakuteiJyuni="00", Time="0000", Odds="0000")
    races, entries, outcomes = _describe(world.replacing(race))
    rows = _of_race(races, entries, race.race_id)

    assert races.final[races.race_id == race.race_id].tolist() == [True]
    assert not decided_races(races, entries)[races.race_id == race.race_id].any()
    assert not outcomes.started[rows].any()
    assert np.isnan(outcomes.values["win"][rows]).all()


def test_margin_is_per_kilometre_and_capped(world: RawWorld) -> None:
    race = raw_race(
        EXTRA_DAY,
        horses=HORSES,
        finishes=[1, 2, 3, 4, 5],
        odds=[2, 3, 5, 9, 20],
        seconds=[94.0, 94.8, 95.6, 100.0, 110.0],
    )
    races, entries, outcomes = _describe(world.replacing(race))
    rows = _of_race(races, entries, race.race_id)

    np.testing.assert_allclose(outcomes.values["perf"][rows], [0, -0.5, -1.0, -3.75, -4.0])
    field = outcomes.values["perf_rel"][rows]
    assert field.sum() == pytest.approx(0)


def test_early_position_uses_the_first_recorded_corner(world: RawWorld) -> None:
    race = raw_race(EXTRA_DAY, horses=HORSES, finishes=[1, 2, 3, 4, 5], odds=[2, 3, 5, 9, 20])
    race = race.with_entry(1, Jyuni1c="05", Jyuni2c="01").with_entry(2, Jyuni1c="00", Jyuni2c="03")
    races, entries, outcomes = _describe(world.replacing(race))
    rows = _of_race(races, entries, race.race_id)

    np.testing.assert_allclose(outcomes.values["early"][rows[:2]], [1.0, 0.5])


def test_par_stops_at_27_december_and_ignores_the_year_itself(world: RawWorld) -> None:
    races, _, before = _describe(world)
    in_2005 = (races.year == 2005) & np.isin(races.surface, (TURF, DIRT))
    assert np.isfinite(before.fitted["race_par"][in_2005]).all()

    def par(day: date) -> np.ndarray:
        slow = raw_race(
            day,
            1,
            horses=HORSES,
            finishes=[1, 2, 3, 4, 5],
            odds=[2, 3, 5, 9, 20],
            seconds=[60.0, 61.0, 62.0, 63.0, 64.0],
            venue="09",
        )
        changed_races, _, outcomes = _describe(world.replacing(slow))
        kept = np.isin(changed_races.race_id, races.race_id[in_2005])
        return np.asarray(outcomes.fitted["race_par"][kept & (changed_races.year == 2005)])

    # The slow and fast races share the Nakayama 1600 m course configuration.
    assert not np.allclose(par(date(2004, 12, 27)), before.fitted["race_par"][in_2005])
    np.testing.assert_allclose(par(date(2004, 12, 28)), before.fitted["race_par"][in_2005])


def test_history_without_curve_years_is_rejected(world: RawWorld) -> None:
    late = replace(world, races=tuple(race for race in world.races if race.day.year == 2005))
    with pytest.raises(ValueError, match="up to 2004"):
        _describe(late)
