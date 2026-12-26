"""Tests for the base columns that are known before a race day."""

from datetime import date

import numpy as np
import pytest

from make_features.asof_history.card import calculate_base
from make_features.asof_history.contract import BASE_COLUMNS
from make_features.asof_history.source import epoch_day
from tests.asof_fixtures import TARGET_DAY, RawRace, RawWorld, decoded, raw_race, small_world

HORSES = [f"200109000{index}" for index in range(1, 9)]
CARD_COLUMNS = ("fn", "ug", "early_rel", "gt_c_pfres", "gt_cc_pfres", "st_c_pfres")


@pytest.fixture(scope="module")
def world() -> RawWorld:
    return small_world()


def _base(world: RawWorld, race: RawRace) -> dict[str, np.ndarray]:
    """Return the base columns of one race by name, in horse-number order."""
    races, entries, workouts = decoded(world)
    base = calculate_base(races, entries, workouts, races.race_id == race.race_id)
    assert len(base.entry) == len(race.se)
    return {column.name: base.values[:, index] for index, column in enumerate(BASE_COLUMNS)}


def test_a_later_scratch_does_not_change_card_level_columns(world: RawWorld) -> None:
    race = world.race(TARGET_DAY)
    scratched = race.with_entry(3, IJyoCD="1", KakuteiJyuni="00", Time="0000", Odds="0000")
    before, after = _base(world, race), _base(world.replacing(scratched), race)

    assert set(before["fn"]) == {9}
    for name in CARD_COLUMNS:
        np.testing.assert_array_equal(before[name], after[name], err_msg=name)


def test_a_scratch_is_not_a_past_start(world: RawWorld) -> None:
    race = world.race(TARGET_DAY)
    horse = str(race.se[0]["KettoNum"])
    last = max(
        (item for item in world.races if item.day < date(2005, 2, 25)),
        key=lambda item: (any(row["KettoNum"] == horse for row in item.se), item.day),
    )
    number = next(int(str(row["Umaban"])) for row in last.se if row["KettoNum"] == horse)
    before = _base(world, race)
    after = _base(world.replacing(last.with_entry(number, IJyoCD="1", KakuteiJyuni="00")), race)

    assert before["rest"][0] == (TARGET_DAY - last.day).days
    assert after["nstart"][0] == before["nstart"][0] - 1
    assert after["rest"][0] > before["rest"][0]


def test_first_time_starters_have_priors_and_missing_lags(world: RawWorld) -> None:
    race = raw_race(
        TARGET_DAY, 3, horses=HORSES, finishes=list(range(1, 9)), odds=[5.0] * 8, distance=1600
    )
    base = _base(world.replacing(race), race)

    np.testing.assert_array_equal(base["nstart"], np.zeros(8))
    np.testing.assert_array_equal(base["h_all_n"], np.zeros(8))
    np.testing.assert_array_equal(base["h_all_win"], np.zeros(8))
    # Every debutant of a trainer shares the first-start and no-rest windows.
    np.testing.assert_array_equal(base["trf_n"], base["trr_n"])
    for name in ("rest", "fig_l1", "fig_max5", "same_jockey", "d_dist", "p_ijyo"):
        assert np.isnan(base[name]).all(), name
    np.testing.assert_allclose(base["ug"], np.arange(8) / 7, rtol=1e-6)
    np.testing.assert_allclose(base["kal_perf_var"], np.full(8, 0.6), rtol=1e-6)


@pytest.mark.parametrize(("distance", "same_band"), [(1200, False), (1201, True), (1400, True)])
def test_distance_bands_close_on_the_right(world: RawWorld, distance: int, same_band: bool) -> None:
    past = raw_race(
        date(2005, 1, 9),
        horses=HORSES,
        finishes=list(range(1, 9)),
        odds=[5.0] * 8,
        distance=1400,
    )
    race = raw_race(
        TARGET_DAY, 3, horses=HORSES, finishes=list(range(1, 9)), odds=[5.0] * 8, distance=distance
    )
    base = _base(world.replacing(past, race), race)

    np.testing.assert_array_equal(base["h_s_n"], np.ones(8))
    np.testing.assert_array_equal(base["h_sd_n"], np.full(8, float(same_band)))


def test_the_trainer_region_is_compared_with_the_venue(world: RawWorld) -> None:
    race = raw_race(
        TARGET_DAY,
        3,
        horses=HORSES,
        finishes=list(range(1, 9)),
        odds=[5.0] * 8,
        venue="09",
    ).with_entry(3, TozaiCD="3")
    base = _base(world.replacing(race), race)

    # Regions alternate between east (1) and west (2); venue 09 is in the west.
    np.testing.assert_array_equal(base["tozai_away"], [1, 0, np.nan, 0, 1, 0, 1, 0])


def test_only_target_races_are_returned(world: RawWorld) -> None:
    races, entries, workouts = decoded(world)
    targets = races.day == epoch_day(TARGET_DAY)
    base = calculate_base(races, entries, workouts, targets)

    assert base.values.dtype == np.float32
    assert set(races.day[entries.race[base.entry]]) == {epoch_day(TARGET_DAY)}
    rows = sum(len(race.se) for race in world.races if race.day == TARGET_DAY)
    assert base.values.shape == (rows, len(BASE_COLUMNS))
