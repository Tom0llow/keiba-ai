"""Total the profit of recorded purchases from stored payouts (ADR-066).

Receipts are never stored: they are calculated from the ledger and the payouts each time, so
a later correction of either one also corrects the totals. Only decided races count; a race
without a payout yet, and one that cannot be settled, are reported beside the totals.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date

from models.betting.purchase_ledger import Purchase
from models.betting.settlement import PurchaseReceipt, settle_purchase
from models.serialization.ticket_payouts import read_ticket_payouts

_RACE_KEY_COLUMNS = ("idYear", "idMonthDay", "idJyoCD", "idKaiji", "idNichiji", "idRaceNum")
_PROVISIONAL, _FINAL, _CANCELLED = "1", "2", "9"


@dataclass(frozen=True)
class RaceResults:
    """Hold the known results of races by race ID.

    ``provisional`` rows decide a race only until its ``final`` row exists, and a cancelled
    race is one without any payout row.
    """

    final: Mapping[str, Mapping[str, object]]
    provisional: Mapping[str, Mapping[str, object]]
    cancelled: frozenset[str]

    @classmethod
    def from_rows(
        cls, rows: Iterable[Mapping[str, object]], cancelled: Iterable[str] = ()
    ) -> RaceResults:
        """Sort stored payout rows by their ``headDataKubun``; other rows are ignored."""
        final: dict[str, Mapping[str, object]] = {}
        provisional: dict[str, Mapping[str, object]] = {}
        without_race = set(cancelled)
        for row in rows:
            race_id = "".join(str(row[column]) for column in _RACE_KEY_COLUMNS)
            kubun = row["headDataKubun"]
            if kubun == _FINAL:
                final[race_id] = row
            elif kubun == _PROVISIONAL:
                provisional[race_id] = row
            elif kubun == _CANCELLED:
                without_race.add(race_id)
        return cls(final, provisional, frozenset(without_race))

    def has(self, race_id: str) -> bool:
        """Return whether the race has a payout row or was cancelled."""
        return race_id in self.final or race_id in self.provisional or race_id in self.cancelled


@dataclass(frozen=True)
class ProfitTotals:
    """Hold the totals of decided races, and the races that are left out of them."""

    purchased_yen: int = 0
    payout_yen: int = 0
    refund_yen: int = 0
    races: int = 0
    hit_races: int = 0
    undecided_races: int = 0
    undecided_yen: int = 0
    unsettleable_races: int = 0
    unsettleable_yen: int = 0
    # Whether a provisional payout decided any of the races.
    provisional: bool = False

    @property
    def receipt_yen(self) -> int:
        """Return payouts and refunds together."""
        return self.payout_yen + self.refund_yen

    @property
    def profit_yen(self) -> int:
        """Return the receipt minus the purchases; a refund never reduces the purchases."""
        return self.receipt_yen - self.purchased_yen

    @property
    def recovery_permille(self) -> int | None:
        """Return the recovery rate in 0.1% steps, rounded down, or None without purchases."""
        return self.receipt_yen * 1000 // self.purchased_yen if self.purchased_yen else None


def race_day_purchases(purchases: Iterable[Purchase], day: date) -> tuple[Purchase, ...]:
    """Return the purchases of one race day."""
    return tuple(item for item in purchases if item.race_id[:8] == f"{day:%Y%m%d}")


def year_purchases(purchases: Iterable[Purchase], through: date) -> tuple[Purchase, ...]:
    """Return the purchases from January 1 through one day of its year."""
    first, last = f"{through:%Y}0101", f"{through:%Y%m%d}"
    return tuple(item for item in purchases if first <= item.race_id[:8] <= last)


def total_profit(purchases: Iterable[Purchase], results: RaceResults) -> ProfitTotals:
    """Settle the purchases race by race and return their totals.

    One purchase that cannot be settled takes its whole race out of the totals.
    """
    by_race: dict[str, list[Purchase]] = {}
    for purchase in purchases:
        by_race.setdefault(purchase.race_id, []).append(purchase)
    purchased = payout = refund = races = hits = 0
    undecided = undecided_yen = unsettleable = unsettleable_yen = 0
    provisional = False
    for race_id, bets in by_race.items():
        stake = sum(bet.stake_yen for bet in bets)
        if not results.has(race_id):
            undecided += 1
            undecided_yen += stake
            continue
        try:
            receipts = _receipts(race_id, bets, results)
        except ValueError:
            # An unsettleable purchase, or a payout row that cannot be read.
            unsettleable += 1
            unsettleable_yen += stake
            continue
        race_payout = sum(receipt.payout_yen for receipt in receipts)
        purchased += stake
        payout += race_payout
        refund += sum(receipt.refund_yen for receipt in receipts)
        races += 1
        hits += race_payout > 0
        provisional |= race_id not in results.final and race_id in results.provisional
    return ProfitTotals(
        purchased_yen=purchased,
        payout_yen=payout,
        refund_yen=refund,
        races=races,
        hit_races=hits,
        undecided_races=undecided,
        undecided_yen=undecided_yen,
        unsettleable_races=unsettleable,
        unsettleable_yen=unsettleable_yen,
        provisional=provisional,
    )


def _receipts(race_id: str, bets: list[Purchase], results: RaceResults) -> list[PurchaseReceipt]:
    row = results.final.get(race_id) or results.provisional.get(race_id)
    if row is None:
        # Every ticket on a cancelled race is refunded.
        return [PurchaseReceipt(payout_yen=0, refund_yen=bet.stake_yen) for bet in bets]
    payouts = read_ticket_payouts(row)
    return [settle_purchase(bet, payouts) for bet in bets]


__all__ = [
    "ProfitTotals",
    "RaceResults",
    "race_day_purchases",
    "total_profit",
    "year_purchases",
]
