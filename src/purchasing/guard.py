"""Decide whether an order may be bought now."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Literal

from models.betting.purchase_ledger import JST, PurchaseLedger
from purchasing.journal import PurchaseJournal, SentRace
from purchasing.order import OrderBet, PurchaseOrder, race_key

RefusalReason = Literal[
    "disabled",
    "stopped",
    "unresolved_race",
    "already_sent",
    "not_race_day",
    "too_late",
    "ledger_unconfirmed",
    "ledger_ahead",
    "ledger_incomplete",
    "race_limit",
    "day_limit",
    "year_limit",
]


class PurchaseRefused(RuntimeError):
    """An order that may not be bought, with the reason."""

    def __init__(self, reason: RefusalReason, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason


@dataclass(frozen=True)
class Limits:
    """Most yen per race, race day and calendar year, counted over all recorded purchases."""

    race_yen: int
    day_yen: int
    year_yen: int


def missing_bets(race: SentRace, ledger: PurchaseLedger) -> tuple[OrderBet, ...]:
    """Return the sent bets that the ledger does not have.

    Only entries made since the race was sent can be this purchase. The same bet can also have
    been bought by hand before, and the ledger was locked in between.
    """
    recorded = Counter(
        OrderBet(item.bet_type, item.selection, item.stake_yen)
        for item in ledger.purchases
        if race_key(item.race_id) == race_key(race.race_id)
        and (race.started_at is None or item.recorded_at >= race.started_at)
    )
    return tuple((Counter(race.bets) - recorded).elements())


def check_switches(
    journal: PurchaseJournal, *, buying: bool, ignore: str | None = None
) -> tuple[SentRace, ...]:
    """Check what a person or an unknown outcome has switched off; return the sent races.

    Args:
        journal: State shared by all purchases of this PC.
        buying: Whether something is to be bought; a dry run needs no ``purchase enable``.
        ignore: Race whose own record is left out, because it is being sent now.

    Raises:
        PurchaseRefused: If purchases are disabled, stopped or wait for a person.
        JournalError: If the journal cannot be read.
    """
    if buying and not journal.enabled:
        raise PurchaseRefused("disabled", "run purchase enable first")
    reason = journal.stop_reason
    if reason is not None:
        raise PurchaseRefused("stopped", reason)
    sent = tuple(race for race in journal.sent_races() if race.race_id != ignore)
    for race in sent:
        if race.outcome == "unknown":
            raise PurchaseRefused(
                "unresolved_race",
                f"check race {race.race_id} on the voting site, then run purchase resolve",
            )
    return sent


def check_order(
    order: PurchaseOrder,
    *,
    now: datetime,
    sent: Sequence[SentRace],
    ledger: PurchaseLedger,
    limits: Limits,
    send_lead: timedelta,
) -> None:
    """Check the time, the ledger and the limits; an order is never reduced to fit.

    Args:
        order: The bets of one race.
        now: The current time.
        sent: Every race sent from this PC.
        ledger: The recorded purchases, including those a person made by hand.
        limits: The highest allowed sums.
        send_lead: Time before the sales close after which nothing is sent.

    Raises:
        PurchaseRefused: If any condition does not hold.
    """
    race_day = f"{order.race_date:%Y%m%d}"
    key = race_key(order.race_id)
    if any(race_key(race.race_id) == key for race in sent):
        raise PurchaseRefused("already_sent", f"race {order.race_id} was sent before")
    if now.astimezone(JST).date() != order.race_date:
        raise PurchaseRefused("not_race_day", "the race is not today")
    if now >= order.sales_close - send_lead:
        raise PurchaseRefused("too_late", f"sales close at {order.sales_close:%H:%M}")
    midnight = datetime.combine(order.race_date, time(0), tzinfo=JST)
    confirmed = ledger.latest_confirmation
    if confirmed is None or confirmed < midnight:
        raise PurchaseRefused(
            "ledger_unconfirmed", "confirm today's ledger with model record-purchases"
        )
    # Entries must not go back in time, so the purchase could not be recorded afterwards.
    if max([confirmed, *(item.recorded_at for item in ledger.purchases)]) > now:
        raise PurchaseRefused("ledger_ahead", "the ledger's last entry is later than the clock")
    for race in sent:
        if race.outcome == "accepted" and missing_bets(race, ledger):
            # Another ledger, or an entry lost between the purchase and its record.
            raise PurchaseRefused(
                "ledger_incomplete", f"the ledger lacks purchases of race {race.race_id}"
            )
    race_spent = sum(item.stake_yen for item in ledger.purchases if race_key(item.race_id) == key)
    day_spent = sum(
        item.stake_yen for item in ledger.purchases if item.race_id.startswith(race_day)
    )
    sums: tuple[tuple[RefusalReason, int, int], ...] = (
        ("race_limit", race_spent, limits.race_yen),
        ("day_limit", day_spent, limits.day_yen),
        ("year_limit", ledger.annual_spent_yen(order.race_date.year), limits.year_yen),
    )
    for reason, spent, limit in sums:
        if spent + order.total_yen > limit:
            raise PurchaseRefused(
                reason, f"{spent} yen spent + {order.total_yen} yen exceeds {limit} yen"
            )
