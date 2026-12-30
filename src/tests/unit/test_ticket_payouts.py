"""Tests for reading payout rows into ledger bet types (ADR-066)."""

import pytest

from models.betting.purchase_ledger import BET_TYPES
from models.serialization.ticket_payouts import PAYOUT_BET_TYPES, read_ticket_payouts
from tests.payout_fixtures import NORMAL, payout_row

RACE_ID = "2027011006010401"


def test_every_ledger_bet_type_has_a_payout() -> None:
    assert set(PAYOUT_BET_TYPES) == set(BET_TYPES)


def test_payouts_use_the_selections_of_the_ledger() -> None:
    payouts = read_ticket_payouts(payout_row(RACE_ID))

    assert {name: dict(paid) for name, paid in payouts.paid.items()} == {
        "win": {"07": 480},
        "place": {"07": 180, "03": 230, "12": 350},
        "bracket_quinella": {"02-04": 900},
        "quinella": {"03-07": 1200},
        "quinella_place": {"03-07": 460, "07-12": 800, "03-12": 1010},
        "exacta": {"07-03": 2100},
        "trio": {"03-07-12": 3450},
        "trifecta": {"07-03-12": 15600},
    }
    assert payouts.unsettleable == frozenset()


def test_refunds_are_read_by_horse_bracket_and_same_bracket() -> None:
    payouts = read_ticket_payouts(
        payout_row(RACE_ID, refunded=(5, 18), refunded_brackets=(3,), refunded_same_brackets=(8,))
    )

    assert payouts.refunded_horses == {"05", "18"}
    assert payouts.refunded_brackets == {"03"}
    assert payouts.refunded_same_brackets == {"08"}


@pytest.mark.parametrize("kind", ["TokubaraiFlag", "FuseirituFlag"])
@pytest.mark.parametrize(
    ("flag", "bet_type"),
    [
        (0, "win"),
        (1, "place"),
        (2, "bracket_quinella"),
        (3, "quinella"),
        (4, "quinella_place"),
        (6, "exacta"),
        (7, "trio"),
        (8, "trifecta"),
    ],
)
def test_a_special_payout_or_invalid_result_marks_only_its_bet_type(
    kind: str, flag: int, bet_type: str
) -> None:
    payouts = read_ticket_payouts(payout_row(RACE_ID, flags=(f"{kind}{flag}",)))

    assert payouts.unsettleable == {bet_type}


def test_the_amount_of_a_special_payout_does_not_hide_the_other_bet_types() -> None:
    row = payout_row(RACE_ID, flags=("TokubaraiFlag8",))
    row |= {"PaySanrentan0Kumi": "000000", "PaySanrentan0Pay": "000000070"}

    payouts = read_ticket_payouts(row)

    assert payouts.unsettleable == {"trifecta"}
    assert payouts.paid["trifecta"] == {}
    assert payouts.paid["win"] == {"07": 480}


@pytest.mark.parametrize(
    ("column", "value", "message"),
    [
        ("PayTansyo0Pay", "480", "nine-digit"),
        ("PayTansyo0Pay", None, "nine-digit"),
        ("PayTansyo0Pay", "000000000", "must be positive"),
        ("PayTansyo1Pay", "000000480", "without a selection"),
        ("PayTansyo1Umaban", "07", "duplicate"),
        ("PayTansyo0Umaban", "7", "invalid selection"),
        ("PayUmaren0Kumi", "0703", "invalid selection"),
        ("PayUmatan0Kumi", "0700", "invalid selection"),
        ("PayWakuren0Umaban", "0204", "invalid selection"),
        ("HenkanUma0", None, "HenkanUma0 must be 0 or 1"),
        ("HenkanWaku7", "", "HenkanWaku7 must be 0 or 1"),
        ("FuseirituFlag8", "2", "FuseirituFlag8 must be 0 or 1"),
    ],
)
def test_a_malformed_row_is_rejected(column: str, value: object, message: str) -> None:
    row = payout_row(RACE_ID)
    assert column in row

    with pytest.raises(ValueError, match=message):
        read_ticket_payouts(row | {column: value})


def test_a_bet_type_that_paid_nobody_has_no_payouts() -> None:
    paid = {name: payouts for name, payouts in NORMAL.items() if name != "bracket_quinella"}

    assert read_ticket_payouts(payout_row(RACE_ID, paid=paid)).paid["bracket_quinella"] == {}
