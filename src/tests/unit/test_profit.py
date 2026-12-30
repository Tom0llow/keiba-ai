"""Tests for the day and year totals of recorded purchases (ADR-066)."""

from datetime import date

import pytest

from models.betting.profit import (
    ProfitTotals,
    RaceResults,
    race_day_purchases,
    total_profit,
    year_purchases,
)
from tests.payout_fixtures import payout_row, purchase

RACE_1 = "2027011006010401"
RACE_2 = "2027011006010402"
RACE_3 = "2027011006010403"
RACE_4 = "2027011006010404"


def test_totals_count_decided_races_and_report_the_others_beside_them() -> None:
    results = RaceResults.from_rows(
        [
            payout_row(RACE_1),
            payout_row(RACE_2, kubun="1", refunded=(5,)),
            payout_row(RACE_3, flags=("TokubaraiFlag0",)),
        ]
    )
    totals = total_profit(
        [
            purchase(RACE_1, "win", "07", 200),
            purchase(RACE_1, "trio", "01-02-03", 100),
            purchase(RACE_2, "win", "05", 300),
            purchase(RACE_2, "quinella", "03-08", 100),
            # One ticket that cannot be settled takes the whole race out.
            purchase(RACE_3, "win", "07", 100),
            purchase(RACE_3, "place", "07", 400),
            purchase(RACE_4, "win", "01", 600),
        ],
        results,
    )

    assert totals == ProfitTotals(
        purchased_yen=700,
        payout_yen=960,
        refund_yen=300,
        races=2,
        # A race with only a refund is not a hit.
        hit_races=1,
        undecided_races=1,
        undecided_yen=600,
        unsettleable_races=1,
        unsettleable_yen=500,
        provisional=True,
    )
    assert (totals.receipt_yen, totals.profit_yen) == (1260, 560)


def test_a_finalized_payout_replaces_the_provisional_one_in_any_order() -> None:
    final = payout_row(RACE_1, paid={"win": {"03": 990}})
    provisional = payout_row(RACE_1, kubun="1")

    for rows in ([final, provisional], [provisional, final]):
        totals = total_profit([purchase(RACE_1, "win", "03")], RaceResults.from_rows(rows))
        assert (totals.receipt_yen, totals.provisional) == (990, False)


@pytest.mark.parametrize("known_by", ["payout row", "race card"])
def test_a_cancelled_race_refunds_every_ticket(known_by: str) -> None:
    results = (
        RaceResults.from_rows([payout_row(RACE_1, kubun="9")])
        if known_by == "payout row"
        else RaceResults.from_rows([], [RACE_1])
    )

    totals = total_profit(
        [purchase(RACE_1, "win", "07", 500), purchase(RACE_1, "trifecta", "07-03-12")], results
    )

    assert (totals.refund_yen, totals.profit_yen) == (600, 0)
    assert (totals.races, totals.hit_races, totals.provisional) == (1, 0, False)


@pytest.mark.parametrize("kubun", ["1", "2"])
def test_a_payout_wins_over_a_cancellation_mark(kubun: str) -> None:
    results = RaceResults.from_rows([payout_row(RACE_1, kubun=kubun)], [RACE_1])

    totals = total_profit([purchase(RACE_1, "win", "07")], results)

    assert (totals.payout_yen, totals.refund_yen) == (480, 0)


def test_a_deleted_or_malformed_row_never_counts_as_a_loss() -> None:
    deleted = RaceResults.from_rows([payout_row(RACE_1, kubun="0")])
    malformed = RaceResults.from_rows([payout_row(RACE_1) | {"PayTansyo0Pay": "x"}])
    bets = [purchase(RACE_1, "win", "01")]

    assert total_profit(bets, deleted) == ProfitTotals(undecided_races=1, undecided_yen=100)
    assert total_profit(bets, malformed) == ProfitTotals(unsettleable_races=1, unsettleable_yen=100)


@pytest.mark.parametrize(
    ("purchased", "receipt", "permille"),
    [(0, 0, None), (1000, 1850, 1850), (300, 200, 666), (10000, 9999, 999), (100, 0, 0)],
)
def test_the_recovery_rate_is_rounded_down_and_absent_without_purchases(
    purchased: int, receipt: int, permille: int | None
) -> None:
    totals = ProfitTotals(purchased_yen=purchased, payout_yen=receipt)

    assert totals.recovery_permille == permille


def test_a_day_and_a_year_select_purchases_by_the_race_date() -> None:
    bets = [
        purchase(f"{day}06010401", "win", "01")
        for day in ("20261227", "20270104", "20270110", "20270111")
    ]

    assert race_day_purchases(bets, date(2027, 1, 10)) == (bets[2],)
    assert year_purchases(bets, date(2027, 1, 10)) == (bets[1], bets[2])
    assert year_purchases(bets, date(2026, 12, 31)) == (bets[0],)
