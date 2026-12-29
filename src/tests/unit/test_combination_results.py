"""Tests for decoding final odds and payouts of win, quinella, wide and trio."""

from collections.abc import Callable
from datetime import date

import numpy as np
import pytest

from make_datamart.combination_results import (
    RESULT_COLUMNS,
    RaceCombinations,
    decode_combination_results,
)
from make_features.asof_history.combinations import runner_pairs, runner_trios
from tests.asof_fixtures import RawRace, raw_race, result_rows, result_tables, table_of

type Rows = dict[str, list[dict[str, str | None]]]
ODDS = [2.0, 3.0, 5.0, 9.0, 20.0]
NUMBERS = np.arange(1, 6)
STARTED = np.ones(5, dtype=np.bool_)


def _race(finishes: list[int] | None = None) -> RawRace:
    return raw_race(
        date(2005, 3, 5),
        horses=[f"200101000{index}" for index in range(1, 6)],
        finishes=finishes or [3, 1, 5, 2, 4],
        odds=ODDS,
    )


def _decode(
    race: RawRace,
    change: Callable[[Rows], None] | None = None,
    *,
    numbers: np.ndarray = NUMBERS,
    started: np.ndarray = STARTED,
) -> RaceCombinations:
    rows = result_rows(race)
    if change is not None:
        change(rows)
    tables = {name: table_of(rows[name], columns) for name, columns in RESULT_COLUMNS.items()}
    return decode_combination_results(tables).of_race(race.race_id, numbers, started)


def _paid(
    payouts: np.ndarray | None, members: tuple[np.ndarray, ...]
) -> dict[tuple[int, ...], float]:
    """Return the paid combinations by horse number."""
    assert payouts is not None
    return {
        tuple(int(NUMBERS[part[row]]) for part in members): float(payouts[row])
        for row in np.flatnonzero(payouts).tolist()
    }


def test_results_follow_the_horse_numbers_of_every_combination() -> None:
    actual = _decode(_race())
    pairs, trios = runner_pairs(5), runner_trios(5)
    price = np.array(ODDS)
    pair = price[pairs[0]] * price[pairs[1]]

    assert (actual.payout_status, actual.unlisted_payouts) == ("final", 0)
    np.testing.assert_allclose(actual.final_quinella, np.round(pair / 2, 1), atol=0.051)
    np.testing.assert_allclose(actual.final_wide_low, np.maximum(pair / 6, 1.1), atol=0.051)
    np.testing.assert_allclose(actual.final_wide_high, np.maximum(pair / 4, 1.1), atol=0.051)
    triple = price[trios[0]] * price[trios[1]] * price[trios[2]] / 4
    np.testing.assert_allclose(actual.final_trio, triple, atol=0.051)
    # Horse 2 won, horse 4 came second and horse 1 third.
    assert _paid(actual.win_payouts, (np.arange(5),)) == {(2,): 3.0}
    assert _paid(actual.quinella_payouts, pairs) == {(2, 4): 13.5}
    assert _paid(actual.wide_payouts, pairs) == {(1, 2): 1.1, (1, 4): 3.0, (2, 4): 4.5}
    assert _paid(actual.trio_payouts, trios) == {(1, 2, 4): 13.5}


def test_payouts_are_found_in_any_slot_order() -> None:
    def swap(rows: Rows) -> None:
        row = rows["NL_HR_PAY"][0]
        for name in ("Kumi", "Pay"):
            first, third = f"PayWide0{name}", f"PayWide2{name}"
            row[first], row[third] = row[third], row[first]

    expected, actual = _decode(_race()), _decode(_race(), swap)
    assert expected.wide_payouts is not None
    assert actual.wide_payouts is not None
    np.testing.assert_array_equal(actual.wide_payouts, expected.wide_payouts)


def test_a_dead_heat_pays_every_open_combination() -> None:
    actual = _decode(_race([1, 2, 3, 3, 5]))
    assert set(_paid(actual.quinella_payouts, runner_pairs(5))) == {(1, 2)}
    assert set(_paid(actual.trio_payouts, runner_trios(5))) == {(1, 2, 3), (1, 2, 4)}
    assert set(_paid(actual.wide_payouts, runner_pairs(5))) == {
        *((1, 2), (1, 3), (1, 4), (2, 3), (2, 4)),
    }


def test_a_refunded_horse_has_no_odds_and_no_payout() -> None:
    race = _race([3, 1, 0, 2, 4]).with_entry(3, IJyoCD="3")
    started = NUMBERS != 3
    actual = _decode(race, started=started)
    low, high = runner_pairs(5)
    with_third = (low == 2) | (high == 2)

    assert actual.payout_status == "final"
    np.testing.assert_array_equal(np.isnan(actual.final_quinella), with_third)
    np.testing.assert_array_equal(np.isnan(actual.final_wide_low), with_third)
    assert np.count_nonzero(np.isnan(actual.final_trio)) == 6
    # The labels say that horse 3 started, so a refund would be read as a loss.
    assert _decode(race).payout_status == "refund_mismatch"
    # The other way round, a lost ticket would be read as a refund.
    assert _decode(_race(), started=started).payout_status == "refund_mismatch"


def test_a_payout_to_a_horse_outside_the_runners_is_counted() -> None:
    actual = _decode(_race(), numbers=np.array([1, 2, 3, 5]), started=np.ones(4, dtype=np.bool_))
    # Horse 4 came second: its quinella, two wides and trio cannot be listed.
    assert actual.unlisted_payouts == 4
    assert actual.payout_status == "final"
    assert actual.trio_payouts is not None
    assert not actual.trio_payouts.any()
    assert actual.final_quinella.shape == (6,)


def _repeat(name: str) -> Callable[[Rows], None]:
    return lambda rows: rows[name].append(dict(rows[name][0]))


def _set(name: str, **values: str) -> Callable[[Rows], None]:
    return lambda rows: rows[name][0].update(values)


@pytest.mark.parametrize(
    ("change", "status"),
    [
        (lambda rows: rows["NL_HR_PAY"].clear(), "payout_missing"),
        (_repeat("NL_HR_PAY"), "payout_ambiguous"),
        (_set("NL_HR_PAY", headDataKubun="1"), "payout_not_final"),
        (_set("NL_HR_PAY", TokubaraiFlag7="1"), "special_payout"),
        (_set("NL_HR_PAY", FuseirituFlag0="1"), "unestablished"),
        (_set("NL_HR_PAY", HenkanUma4="1"), "refund_mismatch"),
    ],
)
def test_a_race_that_cannot_be_settled_has_a_reason_and_no_payout(
    change: Callable[[Rows], None], status: str
) -> None:
    actual = _decode(_race(), change)
    assert actual.payout_status == status
    assert actual.unlisted_payouts == 0
    payouts = (
        actual.win_payouts,
        actual.quinella_payouts,
        actual.wide_payouts,
        actual.trio_payouts,
    )
    assert payouts == (None, None, None, None)
    assert np.isfinite(actual.final_quinella).all()


@pytest.mark.parametrize("change", ["other_status", "repeated", "absent"])
@pytest.mark.parametrize(
    ("table", "names"),
    [
        ("NL_O2_ODDS_UMAREN", ["final_quinella"]),
        ("NL_O3_ODDS_WIDE", ["final_wide_low", "final_wide_high"]),
        ("NL_O5_ODDS_SANREN", ["final_trio"]),
    ],
)
def test_odds_without_one_final_row_are_missing(change: str, table: str, names: list[str]) -> None:
    changes: dict[str, Callable[[Rows], None]] = {
        "other_status": _set(table, headDataKubun="4"),
        "repeated": _repeat(table),
        "absent": lambda rows: rows[table].clear(),
    }
    actual = _decode(_race(), changes[change])
    odds = ("final_quinella", "final_wide_low", "final_wide_high", "final_trio")
    assert [name for name in odds if np.isnan(getattr(actual, name)).all()] == names
    assert all(np.isfinite(getattr(actual, name)).all() for name in odds if name not in names)


def test_marks_and_empty_combinations_have_no_odds() -> None:
    def change(rows: Rows) -> None:
        rows["NL_O5_OddsSanrenInfo"][0]["OddsSanrenInfoOdds"] = "******"
        rows["NL_O5_OddsSanrenInfo"].extend(
            {**rows["NL_O5_OddsSanrenInfo"][0], "OddsSanrenInfoKumi": ""} for _ in range(2)
        )

    actual = _decode(_race(), change)
    assert np.flatnonzero(np.isnan(actual.final_trio)).tolist() == [0]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_repeat("NL_O5_OddsSanrenInfo"), "name a combination twice"),
        (_set("NL_O2_ODDS_UMAREN", OddsUmarenInfo1Kumi="0102"), "not in its fixed slot"),
        (_set("NL_O3_ODDS_WIDE", OddsWideInfo0Kumi="0203"), "not in its fixed slot"),
        (_set("NL_HR_PAY", PayUmaren0Pay="000000000"), "must come together"),
        (_set("NL_HR_PAY", PayWide6Pay="000000110"), "must come together"),
        (_set("NL_HR_PAY", PayWide1Kumi="0102"), "paid twice"),
    ],
)
def test_malformed_results_are_rejected(change: Callable[[Rows], None], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _decode(_race(), change)


def test_runners_must_have_rising_numbers() -> None:
    with pytest.raises(ValueError, match="rising horse numbers"):
        _decode(_race(), numbers=NUMBERS[::-1])


def test_races_are_looked_up_by_their_own_rows() -> None:
    first = _race()
    second = raw_race(
        date(2005, 3, 5),
        2,
        horses=[f"200101000{index}" for index in range(1, 7)],
        finishes=[6, 5, 4, 3, 2, 1],
        odds=[4.0, 4.0, 6.0, 7.0, 8.0, 9.0],
    )
    results = decode_combination_results(result_tables([second, first]))
    alone = _decode(first)
    together = results.of_race(first.race_id, NUMBERS, STARTED)
    for name in ("final_quinella", "final_trio", "wide_payouts", "trio_payouts"):
        np.testing.assert_array_equal(getattr(together, name), getattr(alone, name))
