"""Tests for payout and refund settlement under ADR-043 and ADR-066."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

import pytest

from models.betting.policy import Bet
from models.betting.purchase_ledger import LedgerBetType
from models.betting.settlement import (
    PurchaseReceipt,
    UnsettleablePurchase,
    settle_bets,
    settle_purchase,
)
from models.serialization.final_odds_observations import RacePayouts
from models.serialization.ticket_payouts import read_ticket_payouts
from tests.payout_fixtures import NORMAL, payout_row, purchase

JST = ZoneInfo("Asia/Tokyo")
RACE_ID = "2025010101010101"


def test_settle_bets_pays_wins_loses_and_refunds_in_yen() -> None:
    settled = settle_bets(
        [
            _bet("01", "win", 1_000),
            _bet("02", "place", 100),
            _bet("03", "win", 300),
            _bet("04", "win", 500),
        ],
        _payouts(refunded=("04",)),
    )

    assert [(item.payout_yen, item.refund_yen, item.receipt_yen) for item in settled] == [
        (4_800, 0, 4_800),
        (230, 0, 230),
        (0, 0, 0),
        (0, 500, 500),
    ]


def test_settle_bets_pays_each_dead_heat_payout_row() -> None:
    settled = settle_bets(
        [_bet("01", "win", 100), _bet("02", "win", 100)],
        _payouts(win=(("01", 4.8), ("02", 6.0))),
    )

    assert [item.receipt_yen for item in settled] == [480, 600]


def test_settle_bets_rejects_bets_for_another_race() -> None:
    with pytest.raises(ValueError, match="matching race"):
        settle_bets([_bet("01", "win", 100, race_id="other")], _payouts())


@pytest.mark.parametrize(
    ("bet_type", "selection", "payout"),
    [
        ("win", "07", 480),
        ("win", "03", 0),
        ("place", "12", 350),
        ("place", "01", 0),
        ("bracket_quinella", "02-04", 900),
        ("bracket_quinella", "04-04", 0),
        ("quinella", "03-07", 1200),
        ("quinella", "07-12", 0),
        ("quinella_place", "07-12", 800),
        ("quinella_place", "01-07", 0),
        ("exacta", "07-03", 2100),
        ("exacta", "03-07", 0),
        ("trio", "03-07-12", 3450),
        ("trio", "03-07-11", 0),
        ("trifecta", "07-03-12", 15600),
        ("trifecta", "07-12-03", 0),
    ],
)
def test_settle_purchase_pays_every_bet_type_by_its_own_order_rule(
    bet_type: LedgerBetType, selection: str, payout: int
) -> None:
    payouts = read_ticket_payouts(payout_row(RACE_ID))

    receipt = settle_purchase(purchase(RACE_ID, bet_type, selection, 300), payouts)

    assert receipt == PurchaseReceipt(payout_yen=3 * payout, refund_yen=0)


@pytest.mark.parametrize(
    ("bet_type", "codes", "selections"),
    [
        ("win", {"07": 250, "03": 310}, ("07", "03")),
        ("place", {"07": 110, "03": 120, "12": 130, "01": 140}, ("12", "01")),
        ("bracket_quinella", {"24": 400, "44": 500}, ("02-04", "04-04")),
        ("quinella", {"0307": 600, "0712": 700}, ("03-07", "07-12")),
        ("quinella_place", {"0307": 200, "0712": 210, "0107": 220}, ("07-12", "01-07")),
        ("exacta", {"0703": 900, "0307": 950}, ("07-03", "03-07")),
        ("trio", {"030712": 1500, "010307": 1600}, ("03-07-12", "01-03-07")),
        ("trifecta", {"070312": 5000, "070301": 5100}, ("07-03-12", "07-03-01")),
    ],
)
def test_settle_purchase_pays_each_selection_of_a_dead_heat(
    bet_type: LedgerBetType, codes: dict[str, int], selections: tuple[str, ...]
) -> None:
    payouts = read_ticket_payouts(payout_row(RACE_ID, paid={**NORMAL, bet_type: codes}))
    paid = {code.replace("-", ""): code for code in selections}

    for code, selection in paid.items():
        # Brackets are written with one digit in the payout row.
        raw = code if bet_type != "bracket_quinella" else code[1] + code[3]
        receipt = settle_purchase(purchase(RACE_ID, bet_type, selection), payouts)
        assert receipt == PurchaseReceipt(payout_yen=codes[raw], refund_yen=0)


@pytest.mark.parametrize(
    ("bet_type", "selection", "refunded"),
    [
        ("win", "05", True),
        ("win", "07", False),
        ("place", "05", True),
        ("quinella", "05-07", True),
        ("quinella", "03-07", False),
        ("quinella_place", "05-07", True),
        ("exacta", "07-05", True),
        ("trio", "03-05-07", True),
        ("trifecta", "07-03-05", True),
        # Bracket 3 lost every horse and bracket 5 lost one of its two horses.
        ("bracket_quinella", "02-03", True),
        ("bracket_quinella", "03-03", True),
        ("bracket_quinella", "05-05", True),
        ("bracket_quinella", "04-05", False),
        ("bracket_quinella", "02-04", False),
    ],
)
def test_settle_purchase_refunds_the_whole_stake(
    bet_type: LedgerBetType, selection: str, refunded: bool
) -> None:
    payouts = read_ticket_payouts(
        payout_row(RACE_ID, refunded=(5,), refunded_brackets=(3,), refunded_same_brackets=(5,))
    )

    receipt = settle_purchase(purchase(RACE_ID, bet_type, selection, 700), payouts)

    assert receipt.refund_yen == (700 if refunded else 0)
    assert not (refunded and receipt.payout_yen)


@pytest.mark.parametrize("flag", ["TokubaraiFlag3", "FuseirituFlag3"])
def test_settle_purchase_refuses_a_special_payout_even_for_a_refunded_horse(flag: str) -> None:
    payouts = read_ticket_payouts(payout_row(RACE_ID, refunded=(5,), flags=(flag,)))

    with pytest.raises(UnsettleablePurchase, match="special payout"):
        settle_purchase(purchase(RACE_ID, "quinella", "05-07"), payouts)
    assert settle_purchase(purchase(RACE_ID, "win", "07"), payouts).payout_yen == 480


def test_settle_purchase_refuses_a_bet_type_without_any_payout() -> None:
    payouts = read_ticket_payouts(payout_row(RACE_ID, paid={**NORMAL, "bracket_quinella": {}}))

    with pytest.raises(UnsettleablePurchase, match="no payout"):
        settle_purchase(purchase(RACE_ID, "bracket_quinella", "02-04"), payouts)


def _bet(
    horse_number: str,
    bet_type: Literal["win", "place"],
    stake_yen: int,
    *,
    race_id: str = RACE_ID,
) -> Bet:
    return Bet(
        race_id=race_id,
        freeze_at=datetime(2025, 1, 1, 10, tzinfo=JST),
        bet_type=bet_type,
        horse_number=horse_number,
        probability=0.2,
        freeze_odds=6.0,
        estimated_odds=6.0,
        expected_return=1.2,
        kelly_fraction=0.04,
        requested_stake_yen=stake_yen,
        stake_yen=stake_yen,
    )


def _payouts(
    *,
    win: tuple[tuple[str, float], ...] = (("01", 4.8),),
    refunded: tuple[str, ...] = (),
) -> RacePayouts:
    return RacePayouts(
        race_id=RACE_ID,
        paid={
            "win": win,
            "place_low": (("02", 2.3),),
            "place_mid": (("02", 2.3),),
            "quinella": (),
        },
        expected={"win": 1, "place_low": 3, "place_mid": 3, "quinella": 1},
        refund=bool(refunded),
        refunded_horse_numbers=refunded,
    )
