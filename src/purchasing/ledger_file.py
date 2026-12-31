"""Read the purchase ledger file and add bought orders to it (ADR-046, ADR-065).

Callers hold the ledger's lock, because replacing the file is not safe for two writers.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from data.storage.file_replacer import replace_file_if_unchanged
from models.betting.purchase_ledger import (
    LedgerError,
    Purchase,
    PurchaseLedger,
    append_entries,
    parse_ledger,
)
from purchasing.guard import missing_bets
from purchasing.journal import SentRace
from purchasing.order import PurchaseOrder


def read_ledger(path: Path) -> PurchaseLedger:
    """Read and check the ledger.

    Raises:
        LedgerError: If the file is missing, a symbolic link or invalid.
        OSError: If it cannot be read.
    """
    return parse_ledger(_read(path))


def record_bets(path: Path, race: PurchaseOrder | SentRace, now: datetime) -> None:
    """Append the bets of a bought race without a confirmation, which only a person can give.

    Raises:
        LedgerError: If the ledger is invalid or ends later than ``now``.
        ValueError: If the file changed meanwhile.
        OSError: If it cannot be written.
    """
    original = _read(path)
    purchases = [
        Purchase(race.race_id, bet.bet_type, bet.selection, bet.stake_yen, now) for bet in race.bets
    ]
    updated = append_entries(original, purchases, confirmed_at=now, confirm=False)
    replace_file_if_unchanged(path, updated, expected=original)


def complete_ledger(path: Path, race: SentRace, now: datetime) -> bool:
    """Record a race that a person found bought, unless the ledger already has all of it.

    Purchases that were recorded before the race was sent are not this purchase.

    Returns:
        Whether the bets were added now.

    Raises:
        LedgerError: If the ledger has only some of the bets.
    """
    missing = missing_bets(race, read_ledger(path))
    if not missing:
        return False
    if len(missing) != len(race.bets):
        raise LedgerError(
            f"the ledger has only some of the bets of race {race.race_id}; add the missing "
            "ones with model record-purchases, then run this again"
        )
    # As in the workflow, the entry must not look older than the sending.
    record_bets(path, race, now if race.started_at is None else max(now, race.started_at))
    return True


def _read(path: Path) -> bytes:
    if path.is_symlink():
        raise LedgerError("the ledger must not be a symbolic link")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        raise LedgerError(
            "the ledger does not exist; create it with model record-purchases --create"
        ) from None
