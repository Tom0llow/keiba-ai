"""Tests for the freeze-time market, the runner set and the hold reasons."""

from dataclasses import replace
from datetime import date

import numpy as np
import pytest

from make_features.asof_history.contract import MARKET_COLUMNS
from make_features.asof_history.market import RaceMarket, read_market
from make_features.asof_history.source import epoch_day
from tests.asof_fixtures import RawRace, quinella_row, quotes, raw_race, win_place_row

DAY = date(2005, 3, 5)
START = epoch_day(DAY) * 1440 + 900
ODDS = [2.0, 3.0, 5.0, 9.0, 20.0, 40.0]
NUMBERS = np.arange(1.0, 7.0)


def _race() -> RawRace:
    return raw_race(
        DAY,
        horses=[f"200101000{index}" for index in range(1, 7)],
        finishes=[1, 2, 3, 4, 5, 6],
        odds=ODDS,
    )


def _mislabelled() -> dict[str, str | None]:
    """Return the freeze publication with the right prices under a wrong horse number."""
    return win_place_row(_race(), 5, ODDS, OddsTansyoInfo0Umaban="02")


def _read(race: RawRace, numbers: np.ndarray = NUMBERS, start: int = START) -> RaceMarket | str:
    return read_market(numbers, start, *quotes(race))


def _column(market: RaceMarket | str, name: str) -> np.ndarray:
    assert isinstance(market, RaceMarket), market
    return market.values[:, [column.name for column in MARKET_COLUMNS].index(name)]


def test_a_quote_exactly_five_minutes_before_is_used_and_a_later_one_never() -> None:
    race = _race()
    at_freeze = win_place_row(race, 5, ODDS)
    later = win_place_row(race, 4, [9.0, 9.0, 9.0, 9.0, 9.0, 9.0])
    market = _read(replace(race, o1=(at_freeze, later)))

    np.testing.assert_allclose(_column(market, "m5_o"), ODDS)
    np.testing.assert_array_equal(_column(market, "m5_lead"), [5] * 6)
    assert isinstance(market, RaceMarket)
    assert market.published_minute == START - 5


def test_publications_after_freeze_change_nothing() -> None:
    race = _race()
    kept = replace(race, o1=race.o1[:-1], o2=race.o2[:-1])
    with_later, without = _read(race), _read(kept)

    assert isinstance(with_later, RaceMarket)
    assert isinstance(without, RaceMarket)
    np.testing.assert_array_equal(with_later.values, without.values)


def test_an_old_quote_reports_its_age() -> None:
    race = _race()
    market = _read(replace(race, o1=(win_place_row(race, 11, ODDS),)))

    np.testing.assert_array_equal(_column(market, "m5_lead"), [11] * 6)
    np.testing.assert_array_equal(_column(market, "mv_m10"), [0] * 6)
    assert np.isnan(_column(market, "mv_m20")).all()


def test_a_withdrawn_horse_leaves_the_runners_and_the_market_shares() -> None:
    race = _race()
    market = _read(replace(race, o1=(win_place_row(race, 5, [2.0, None, *ODDS[2:]]),)))

    assert isinstance(market, RaceMarket)
    assert market.runners.tolist() == [True, False, True, True, True, True]
    assert np.exp(_column(market, "m5_lq")).sum() == pytest.approx(1)
    assert np.exp(_column(market, "m5_lp")).sum() == pytest.approx(1)
    np.testing.assert_array_equal(_column(market, "m5_rank"), [1, 2, 3, 4, 5])


def test_earlier_shares_compare_only_the_runners_at_freeze() -> None:
    race = _race()
    earlier = win_place_row(race, 30, ODDS)
    at_freeze = win_place_row(race, 5, [2.0, None, *ODDS[2:]])
    market = _read(replace(race, o1=(earlier, at_freeze)))

    assert np.isfinite(_column(market, "m30_o")).all()
    for name in ("m30_lq", "m30_lp"):
        assert np.exp(_column(market, name)).sum() == pytest.approx(1), name
    strength = 1 / np.array([ODDS[0], *ODDS[2:]])
    np.testing.assert_allclose(np.exp(_column(market, "m30_lq")), strength / strength.sum())


def test_equal_prices_share_their_rank() -> None:
    race = _race()
    prices = [2.0, 5.0, 5.0, 9.0, 20.0, 40.0]
    market = _read(replace(race, o1=(win_place_row(race, 5, prices),)))
    np.testing.assert_array_equal(_column(market, "m5_rank"), [1, 2.5, 2.5, 4, 5, 6])


def test_quinella_shares_halve_the_pairs_of_each_horse() -> None:
    race = _race()
    market = _read(race)
    price = np.outer(ODDS, ODDS) * (1 + 5 / 900) ** 2 / 2
    strength = 1 / np.round(price, 1)
    np.fill_diagonal(strength, 0)
    expected = np.log(strength.sum(axis=1) / strength.sum())

    np.testing.assert_allclose(_column(market, "m5_l2"), expected)


def test_the_quinella_of_every_pair_of_runners_comes_from_the_freeze_publication() -> None:
    race = _race()
    # Horse 2 leaves the win market at freeze, so its pairs belong to no runner.
    without_second = win_place_row(race, 5, [2.0, None, *ODDS[2:]])
    market = _read(replace(race, o1=(without_second,)))
    price = np.array([ODDS[0], *ODDS[2:]]) * (1 + 5 / 900)
    low, high = np.triu_indices(5, 1)

    assert isinstance(market, RaceMarket)
    assert market.quinella_minute == START - 5
    np.testing.assert_allclose(market.quinella_odds, np.round(price[low] * price[high] / 2, 1))


def test_an_unpriced_pair_and_an_older_quinella_are_reported_as_they_are() -> None:
    race = _race()
    older = {**quinella_row(race, 30, ODDS), "OddsUmarenInfo0Odds": "------"}
    market = _read(replace(race, o2=(older, quinella_row(race, 4, ODDS))))

    assert isinstance(market, RaceMarket)
    assert market.quinella_minute == START - 30
    assert np.flatnonzero(np.isnan(market.quinella_odds)).tolist() == [0]


def test_a_missing_quinella_leaves_only_its_columns_missing() -> None:
    market = _read(replace(_race(), o2=()))
    assert isinstance(market, RaceMarket)
    assert market.quinella_minute == -1
    assert market.quinella_odds.shape == (15,)
    assert np.isnan(market.quinella_odds).all()
    for name in ("m5_l2", "m5_tq", "qmv_30", "q_vs_w"):
        assert np.isnan(_column(market, name)).all()
    assert np.isfinite(_column(market, "m5_lq")).all()


def test_a_bad_publication_that_no_lead_selects_is_ignored() -> None:
    race = _race()
    unused = (
        win_place_row(race, 45, ODDS),
        win_place_row(race, 45, ODDS[::-1]),
        win_place_row(race, 50, ODDS, OddsTansyoInfo0Umaban="02"),
    )
    market = _read(replace(race, o1=(*race.o1, *unused), o2=(*race.o2, *_conflict(race, 45))))
    original = _read(race)

    assert isinstance(market, RaceMarket), market
    assert isinstance(original, RaceMarket)
    np.testing.assert_array_equal(market.values, original.values)


def _conflict(race: RawRace, lead: int) -> tuple[dict[str, str | None], ...]:
    return quinella_row(race, lead, ODDS), quinella_row(race, lead, ODDS[::-1])


def test_an_identical_repeated_publication_counts_once() -> None:
    race = _race()
    market = _read(replace(race, o1=(*race.o1, race.o1[-2]), o2=(*race.o2, race.o2[-2])))
    original = _read(race)

    assert isinstance(market, RaceMarket)
    assert isinstance(original, RaceMarket)
    np.testing.assert_array_equal(market.values, original.values)


@pytest.mark.parametrize(
    ("race", "numbers", "start", "reason"),
    [
        (_race(), NUMBERS, -1, "start_time_missing"),
        (_race(), np.array([1.0, 2, 3, 4, 5, np.nan]), START, "card_number_missing"),
        (_race(), np.array([1.0, 2, 3, 4, 5, 5]), START, "card_number_repeated"),
        (replace(_race(), o1=_race().o1[-1:]), NUMBERS, START, "no_quote_before_freeze"),
        (
            replace(_race(), o1=(*_race().o1, win_place_row(_race(), 5, ODDS[::-1]))),
            NUMBERS,
            START,
            "conflicting_publications",
        ),
        (
            replace(_race(), o2=(*_race().o2, quinella_row(_race(), 5, ODDS[::-1]))),
            NUMBERS,
            START,
            "conflicting_publications",
        ),
        (
            replace(_race(), o1=(win_place_row(_race(), 5, ODDS, OddsTansyoInfo0Umaban="02"),)),
            NUMBERS,
            START,
            "quote_slot_mismatch",
        ),
        *(
            (replace(_race(), o1=rows), NUMBERS, START, "conflicting_publications")
            for rows in (
                (win_place_row(_race(), 5, ODDS), _mislabelled()),
                (_mislabelled(), win_place_row(_race(), 5, ODDS)),
            )
        ),
        (_race(), NUMBERS[:5], START, "quote_number_not_on_card"),
        (
            replace(_race(), o1=(win_place_row(_race(), 5, ODDS, OddsTansyoInfo2Odds="0000"),)),
            NUMBERS,
            START,
            "runner_without_votes",
        ),
        (
            replace(_race(), o1=(win_place_row(_race(), 5, [2.0, 3.0, 5.0, 9.0, None, None]),)),
            NUMBERS,
            START,
            "fewer_than_five_runners",
        ),
    ],
)
def test_hold_reasons(race: RawRace, numbers: np.ndarray, start: int, reason: str) -> None:
    assert _read(race, numbers, start) == reason
