"""Tests for decoding raw race, entry, workout and publication columns."""

from datetime import date

import numpy as np
import pytest

from make_features.asof_history import contract, source
from tests.asof_fixtures import (
    RawRace,
    RawWorld,
    decoded,
    quotes,
    raw_race,
    win_place_row,
    workout_row,
)

DAY = date(2005, 3, 5)
HORSES = [f"200101000{index}" for index in range(1, 6)]


def _race(day: date = DAY, number: int = 1, **values: str) -> RawRace:
    race = raw_race(
        day, number, horses=HORSES, finishes=[1, 2, 3, 4, 5], odds=[2.0, 3.0, 5.0, 9.0, 20.0]
    )
    return race.with_ra(**values)


def _world(*races: RawRace, **values: tuple[dict[str, str | None], ...]) -> RawWorld:
    return RawWorld(races, values.get("um", ()), values.get("hc", ()), values.get("wc", ()))


def test_races_keep_final_central_races_in_day_order() -> None:
    cancelled = _race(number=2, headDataKubun="9")
    local = _race(number=3).with_ra(idJyoCD="44")
    unfinished = _race(number=4, headDataKubun="2")
    earlier = _race(date(2005, 2, 5), number=5)
    races, entries, _ = decoded(_world(_race(), cancelled, local, unfinished, earlier))

    assert [str(name)[:8] for name in races.race_id] == ["20050205", "20050305"]
    assert len(entries) == 10
    assert races.start_minute[1] - races.day[1] * 1440 == 15 * 60


def test_races_left_out_of_a_labeled_build_are_named() -> None:
    table = _world(
        _race(),
        _race(number=2, headDataKubun="5"),
        _race(number=3, headDataKubun="2", TrackCD="54"),
        _race(number=4, headDataKubun="9"),
        _race(number=5, headDataKubun="0"),
        _race(number=6).with_ra(idJyoCD="44", headDataKubun="2"),
        _race(number=7, headDataKubun="2", TrackCD="00"),
    ).tables()["NL_RA_RACE"]
    unused = source.find_unused_races(table)

    assert [name[-2:] for name in unused.without_result] == ["02", "07"]
    assert [name[-2:] for name in unused.jumps_without_result] == ["03"]
    assert unused.cancelled == 2


@pytest.mark.parametrize(
    ("condition", "grade", "level"),
    [
        ("701", " ", 1),
        ("005", " ", 2),
        ("010", " ", 3),
        ("016", " ", 4),
        ("999", " ", 5),
        ("999", "L", 5.5),
        ("999", "C", 6),
        ("999", "B", 7),
        ("999", "A", 8),
        ("016", "E", 4),
        ("000", " ", np.nan),
    ],
)
def test_class_levels(condition: str, grade: str, level: float) -> None:
    races, _, _ = decoded(_world(_race(JyokenInfoJyokenCD2=condition, GradeCD=grade)))
    np.testing.assert_array_equal(races.class_level, [level])


def test_horses_without_a_permanent_number_are_left_out() -> None:
    race = _race().with_entry(2, KettoNum="0000000000").with_entry(3, KettoNum="0000000000")
    _, entries, _ = decoded(_world(race))
    assert entries.number.tolist() == [1, 4, 5]


def test_a_listed_horse_leaves_once_its_race_has_a_numbered_card() -> None:
    card = _race().with_listed_horse("2001010009")
    # Nobody has a number yet: every horse stays, so that the freeze step can hold the race.
    listed = _race(number=2)
    listed = RawRace(listed.ra, tuple({**row, "Umaban": "00"} for row in listed.se))
    _, entries, _ = decoded(_world(card, listed))
    assert entries.number.tolist() == [1, 2, 3, 4, 5, 0, 0, 0, 0, 0]
    assert entries.race.tolist() == [0] * 5 + [1] * 5
    assert entries.without_number == 1
    assert decoded(_world(_race()))[1].without_number == 0


def test_a_card_day_keeps_unfinished_cards_without_their_results() -> None:
    races, entries, _ = decoded(
        _world(
            _race(headDataKubun="2"),
            _race(number=2, headDataKubun="9"),
            _race(number=3, headDataKubun="0"),
        ),
        card_days=[DAY],
    )

    assert races.final.tolist() == [False]
    for values in (entries.finish, entries.time, entries.final_odds, entries.abnormal):
        assert np.isnan(values).all()
    assert np.isnan(races.going).all()
    np.testing.assert_array_equal(entries.number, [1, 2, 3, 4, 5])


@pytest.mark.parametrize(("track", "going"), [("11", 2), ("24", 4)])
def test_the_going_is_that_of_the_race_surface(track: str, going: int) -> None:
    race = _race(TrackCD=track, TenkoBabaSibaBabaCD="2", TenkoBabaDirtBabaCD="4")
    races, _, _ = decoded(_world(race))
    assert races.going[0] == going


@pytest.mark.parametrize(
    ("track", "surface", "turn"), [("10", 0, 0), ("17", 0, 2), ("23", 1, 1), ("54", 2, 3)]
)
def test_track_codes_give_surface_and_turn(track: str, surface: int, turn: int) -> None:
    races, _, _ = decoded(_world(_race(TrackCD=track)))
    assert (races.surface[0], races.turn[0]) == (surface, turn)


def test_a_missing_start_time_and_the_prize_before_a_dead_heat() -> None:
    races, _, _ = decoded(
        _world(_race(HassoTime="0000", Honsyokin0="00035000", HonsyokinBefore0="00050000"))
    )
    assert races.start_minute[0] == -1
    assert races.prize[0] == 50000


def test_card_values_are_those_before_a_change() -> None:
    race = _race().with_entry(
        2,
        KisyuCode="J9999",
        KisyuCodeBefore="J0002",
        Futan="560",
        FutanBefore="530",
        MinaraiCD="0",
        MinaraiCDBefore="3",
    )
    _, entries, _ = decoded(_world(race.with_entry(1, KisyuCode="J0002")))

    assert entries.card_jockey[1] == entries.jockey[0]
    assert entries.jockey[1] != entries.jockey[0]
    assert (entries.weight[1], entries.card_weight[1]) == (56.0, 53.0)
    assert entries.card_apprentice[1] == 3
    assert entries.card_weight[0] == entries.weight[0] == 55.0


def test_special_result_values_are_missing() -> None:
    race = _race().with_entry(1, Time="1345", Odds="0000", HaronTimeL3="999")
    _, entries, _ = decoded(_world(race.with_entry(2, Time="0000", Odds="****")))

    assert entries.time[0] == pytest.approx(94.5)
    assert np.isnan([entries.final_odds[0], entries.last3f[0], entries.time[1]]).all()
    assert np.isnan(entries.final_odds[1])


def test_unknown_parents_share_one_code_and_ages_follow_the_birth_date() -> None:
    um: tuple[dict[str, str | None], ...] = (
        {"KettoNum": HORSES[0], "BirthDate": "20010304", "Ketto3Info0HansyokuNum": "S1"},
        {"KettoNum": HORSES[1], "BirthDate": "00000000", "Ketto3Info0HansyokuNum": "S1"},
    )
    _, entries, _ = decoded(_world(_race(), um=um))

    assert entries.sire[0] == entries.sire[1] != entries.sire[2]
    assert entries.sire[2] == entries.sire[3]
    assert entries.age_days[0] == (DAY - date(2001, 3, 4)).days
    assert np.isnan(entries.age_days[1:]).all()


def test_duplicate_keys_are_rejected() -> None:
    race = _race()
    with pytest.raises(ValueError, match="race rows must be unique"):
        decoded(_world(race, race))
    with pytest.raises(ValueError, match="unique by race and horse"):
        decoded(_world(race.with_entry(2, KettoNum=HORSES[0])))


def test_workouts_keep_plausible_sessions_and_mark_unknown_horses() -> None:
    hill = contract.WORKOUTS[0]
    sessions = (
        workout_row(hill, DAY, HORSES[0], 52.0, 12.5),
        workout_row(hill, DAY, "2001999999", 53.0, 12.6),
        workout_row(hill, DAY, HORSES[1], 0.0, 12.5),
        workout_row(hill, DAY, HORSES[1], 52.0, 99.9),
    )
    _, entries, workouts = decoded(_world(_race(), hc=sessions))

    assert workouts["hc"].horse.tolist() == [entries.horse[0], -1]
    np.testing.assert_allclose(workouts["hc"].total, [52.0, 53.0])


def test_publications_are_ordered_and_only_intermediate_ones_count() -> None:
    race = _race()
    odds = [2.0, None, 5.0, 9.0, 20.0]
    rows = (
        win_place_row(race, 5, odds),
        win_place_row(race, 30, [2.0, 3.0, 5.0, 9.0, 20.0], OddsTansyoInfo1Odds="0000"),
        win_place_row(race, 2, odds, headDataKubun="4"),
        win_place_row(race, 3, odds, HappyoTime="03059999"),
        win_place_row(race, 4, odds, OddsTansyoInfo2Umaban="09"),
    )
    win_place, _ = quotes(RawRace(race.ra, race.se, rows))

    start = source.epoch_day(DAY) * 1440 + 900
    assert (start - win_place.minute).tolist() == [30, 5, 4]
    assert win_place.win[0, 1] == 0  # on sale without votes
    assert np.isnan(win_place.win[1, 1])  # withdrawn
    assert np.isnan(win_place.win[:, 5:]).all()
    assert win_place.slots_match.tolist() == [True, True, False]
