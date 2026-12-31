"""Tests for the conditions that every automatic purchase must meet."""

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from models.betting.purchase_ledger import JST, append_entries, parse_bet, parse_ledger
from purchasing.guard import Limits, PurchaseRefused, check_order, check_switches
from purchasing.journal import PurchaseJournal, SentRace
from purchasing.ledger_file import complete_ledger
from purchasing.order import OrderBet, OrderError, PurchaseOrder, parse_order
from tests.purchase_fixtures import BETS, NOW, OTHER_RACE_ID, RACE_ID, ledger_bytes

LIMITS = Limits(race_yen=5_000, day_yen=1_000, year_yen=100_000)


def _order(*bets: str) -> PurchaseOrder:
    return parse_order(RACE_ID, "16:08", bets or BETS)


def _refusal(
    order: PurchaseOrder,
    *,
    now: datetime = NOW,
    ledger: bytes | None = None,
    sent: tuple[SentRace, ...] = (),
    limits: Limits = LIMITS,
) -> str | None:
    try:
        check_order(
            order,
            now=now,
            sent=sent,
            ledger=parse_ledger(ledger_bytes() if ledger is None else ledger),
            limits=limits,
            send_lead=timedelta(seconds=20),
        )
    except PurchaseRefused as exc:
        return exc.reason
    return None


def test_order_keeps_the_bets_and_their_sum() -> None:
    order = _order()

    assert order.total_yen == 700
    assert order.sales_close == datetime(2026, 12, 26, 16, 8, tzinfo=JST)
    assert [bet.horse_numbers for bet in order.bets] == [(3,), (3, 7), (2, 7), (1, 3, 7)]


@pytest.mark.parametrize(
    ("race_id", "close", "bets", "message"),
    [
        (RACE_ID, "16:08", [], "at least one bet"),
        (RACE_ID, "25:00", BETS, "HH:MM"),
        (RACE_ID, "16:08:00", BETS, "HH:MM"),
        # Python reads the first two as 16:00 with an offset and the third as 16:08.
        (RACE_ID, "16-08", BETS, "HH:MM"),
        (RACE_ID, "16+08", BETS, "HH:MM"),
        (RACE_ID, "T1608", BETS, "HH:MM"),
        (RACE_ID, "24:00", BETS, "HH:MM"),
        ("2026122611010111", "16:08", BETS, "venue"),
        (RACE_ID, "16:08", ["win:3:100"], "two-digit"),
        (RACE_ID, "16:08", ["quinella:07-03:100"], "ascending"),
        (RACE_ID, "16:08", ["win:03:150"], "multiple of 100"),
        (RACE_ID, "16:08", ["exacta:03-07:100"], "type must be one of"),
        (RACE_ID, "16:08", ["win:03:100", "win:03:200"], "given twice"),
    ],
)
def test_a_wrong_order_is_refused(race_id: str, close: str, bets: list[str], message: str) -> None:
    with pytest.raises(OrderError, match=message):
        parse_order(race_id, close, bets)


def test_an_order_within_all_limits_passes() -> None:
    assert _refusal(_order()) is None


@pytest.mark.parametrize(
    ("now", "reason"),
    [
        (datetime(2026, 12, 26, 16, 7, 39, tzinfo=JST), None),
        (datetime(2026, 12, 26, 16, 7, 40, tzinfo=JST), "too_late"),
        (datetime(2026, 12, 26, 16, 30, tzinfo=JST), "too_late"),
        (datetime(2026, 12, 25, 23, 59, tzinfo=JST), "not_race_day"),
        (datetime(2027, 1, 2, 15, 0, tzinfo=JST), "not_race_day"),
    ],
)
def test_the_time_must_be_right(now: datetime, reason: str | None) -> None:
    confirmed = datetime(2026, 12, 26, 0, 0, tzinfo=JST)

    assert _refusal(_order(), now=now, ledger=ledger_bytes(confirmed=confirmed)) == reason


@pytest.mark.parametrize(
    ("confirmed", "reason"),
    [
        (datetime(2026, 12, 26, 0, 0, tzinfo=JST), None),
        (datetime(2026, 12, 25, 23, 59, 59, tzinfo=JST), "ledger_unconfirmed"),
    ],
)
def test_the_ledger_must_be_confirmed_on_the_race_day(
    confirmed: datetime, reason: str | None
) -> None:
    assert _refusal(_order(), ledger=ledger_bytes(confirmed=confirmed)) == reason


def test_a_ledger_from_the_future_is_noticed_before_buying() -> None:
    # The purchase could not be recorded: ledger entries must not go back in time.
    ahead = ledger_bytes(confirmed=NOW + timedelta(minutes=5))

    assert _refusal(_order(), ledger=ahead) == "ledger_ahead"


def test_an_automatic_purchase_later_than_the_clock_is_noticed_too() -> None:
    # It adds no confirmation, so the last one is still in the past after the clock is set back.
    later = NOW + timedelta(minutes=5)
    bought = parse_bet(f"{OTHER_RACE_ID}:win:01:100", recorded_at=later)
    ledger = append_entries(ledger_bytes(), [bought], confirmed_at=later, confirm=False)

    assert _refusal(_order(), ledger=ledger) == "ledger_ahead"


def test_settling_a_race_twice_records_it_once_even_after_the_clock_was_set_back(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ledger.jsonl"
    path.write_bytes(ledger_bytes(confirmed=NOW - timedelta(hours=1)))
    race = SentRace(RACE_ID, (OrderBet("win", "03", 100),), "accepted", NOW)
    set_back = NOW - timedelta(minutes=5)

    assert [complete_ledger(path, race, set_back) for _ in range(2)] == [True, False]
    assert len(parse_ledger(path.read_bytes()).purchases) == 1


@pytest.mark.parametrize(
    ("limits", "spent", "reason"),
    [
        # The race already has 300 yen; the order adds 700.
        (Limits(1_000, 9_000, 100_000), f"{RACE_ID}:place:05:300", None),
        (Limits(900, 9_000, 100_000), f"{RACE_ID}:place:05:300", "race_limit"),
        # Another race of the day, bought by hand with a type the system never buys.
        (LIMITS, f"{OTHER_RACE_ID}:exacta:05-02:300", None),
        (LIMITS, f"{OTHER_RACE_ID}:exacta:05-02:400", "day_limit"),
        # Earlier in the year; the day is untouched.
        (LIMITS, "2026010506010101:win:01:99300", None),
        (LIMITS, "2026010506010101:win:01:99400", "year_limit"),
        # Another year does not count.
        (LIMITS, "2025122806050801:win:01:99400", None),
    ],
)
def test_limits_hold_to_the_last_100_yen(limits: Limits, spent: str, reason: str | None) -> None:
    assert _refusal(_order(), ledger=ledger_bytes(spent), limits=limits) == reason


def test_a_race_is_bought_once_and_an_unrecorded_purchase_blocks_the_next() -> None:
    bet = OrderBet("win", "01", 100)

    # The second ID has a mistyped day number; the site cannot tell it from the first.
    for race_id in (RACE_ID, "2026122610010211"):
        sent = (SentRace(race_id, (bet,), "not_accepted", NOW),)
        assert _refusal(_order(), sent=sent) == "already_sent"
    accepted = (SentRace(OTHER_RACE_ID, (bet,), "accepted", NOW),)
    assert _refusal(_order(), sent=accepted) == "ledger_incomplete"
    recorded = ledger_bytes(f"{OTHER_RACE_ID}:win:01:100")
    assert _refusal(_order(), sent=accepted, ledger=recorded) is None


def test_purchases_by_hand_do_not_hide_an_unrecorded_one() -> None:
    accepted = (SentRace(OTHER_RACE_ID, (OrderBet("win", "01", 100),), "accepted", NOW),)
    morning = datetime(2026, 12, 26, 9, 0, tzinfo=JST)

    other_bet = ledger_bytes(f"{OTHER_RACE_ID}:place:05:300")
    same_bet_before = ledger_bytes(f"{OTHER_RACE_ID}:win:01:100", confirmed=morning)

    assert _refusal(_order(), sent=accepted, ledger=other_bet) == "ledger_incomplete"
    assert _refusal(_order(), sent=accepted, ledger=same_bet_before) == "ledger_incomplete"


def test_the_race_limit_counts_a_mistyped_day_number() -> None:
    spent = ledger_bytes("2026122610010211:place:05:300")
    limits = Limits(900, 9_000, 100_000)

    assert _refusal(_order(), ledger=spent, limits=limits) == "race_limit"


def test_switches_are_off_at_first_and_stop_wins(tmp_path: Path) -> None:
    journal = PurchaseJournal(tmp_path / "state")
    reasons = []
    changes: list[Callable[[], None]] = [
        lambda: None,
        journal.enable,
        lambda: journal.stop("why"),
        journal.resume,
    ]
    for change in changes:
        change()
        try:
            check_switches(journal, buying=True)
            reasons.append("open")
        except PurchaseRefused as exc:
            reasons.append(exc.reason)
    journal.disable()
    with pytest.raises(PurchaseRefused, match="disabled"):
        check_switches(journal, buying=True)
    # A dry run spends nothing, so it needs no permission, but it respects a stop.
    assert check_switches(journal, buying=False) == ()
    journal.stop("why")
    with pytest.raises(PurchaseRefused, match="stopped"):
        check_switches(journal, buying=False)

    assert reasons == ["disabled", "open", "stopped", "open"]
