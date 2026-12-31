"""Describe the bets to buy in one race."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Final

from models.betting.purchase_ledger import JST, LedgerBetType, LedgerError, parse_bet

# The bet types that the ADR-063 rule can choose.
ORDER_BET_TYPES: Final = ("win", "quinella", "quinella_place", "trio")
# time.fromisoformat also takes forms such as 16-08, which it reads as 16:00 with an offset.
_CLOCK_TIME: Final = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


def race_key(race_id: str) -> str:
    """Return the date, venue and race number of a race ID.

    JRA holds one meeting per venue and day, so they name a race. The meeting and day numbers
    in between are typed by a person and cannot be compared with the voting site.
    """
    return f"{race_id[:10]}{race_id[14:]}"


class OrderError(ValueError):
    """An order that must not be entered on the voting site."""


@dataclass(frozen=True)
class OrderBet:
    """One bet; ``selection`` has the form of the purchase ledger, for example ``03-07``."""

    bet_type: LedgerBetType
    selection: str
    stake_yen: int

    @property
    def horse_numbers(self) -> tuple[int, ...]:
        """Return the selected horse numbers in ascending order."""
        return tuple(int(part) for part in self.selection.split("-"))


@dataclass(frozen=True)
class PurchaseOrder:
    """The bets of one race and the time its sales close."""

    race_id: str
    sales_close: datetime
    bets: tuple[OrderBet, ...]

    @property
    def race_date(self) -> date:
        """Return the race date."""
        return datetime.strptime(self.race_id[:8], "%Y%m%d").date()

    @property
    def total_yen(self) -> int:
        """Return the sum of all stakes."""
        return sum(bet.stake_yen for bet in self.bets)


def parse_order(race_id: str, sales_close: str, bets: Sequence[str]) -> PurchaseOrder:
    """Build an order from command-line text.

    Args:
        race_id: The 16-digit race ID of the purchase ledger.
        sales_close: The closing time on the race date as ``HH:MM`` (JST).
        bets: Bets as ``<bet_type>:<selection>:<stake_yen>``.

    Raises:
        OrderError: If a part is invalid, a bet is repeated or there is no bet.
    """
    if _CLOCK_TIME.fullmatch(sales_close) is None:
        raise OrderError("the sales close must be HH:MM (JST)")
    close = time.fromisoformat(sales_close)
    if not bets:
        raise OrderError("an order needs at least one bet")
    parsed: list[OrderBet] = []
    for text in bets:
        try:
            # The ledger's own check keeps an order recordable after it was bought.
            purchase = parse_bet(f"{race_id}:{text}", recorded_at=datetime.now(JST))
        except LedgerError as exc:
            raise OrderError(f"bet {text!r}: {exc}") from exc
        if purchase.bet_type not in ORDER_BET_TYPES:
            raise OrderError(f"bet {text!r}: the type must be one of {', '.join(ORDER_BET_TYPES)}")
        parsed.append(OrderBet(purchase.bet_type, purchase.selection, purchase.stake_yen))
    if len({(bet.bet_type, bet.selection) for bet in parsed}) != len(parsed):
        raise OrderError("the same bet is given twice")
    race_date = datetime.strptime(race_id[:8], "%Y%m%d").date()
    return PurchaseOrder(race_id, datetime.combine(race_date, close, tzinfo=JST), tuple(parsed))
