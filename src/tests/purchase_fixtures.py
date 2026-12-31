"""Shared made-up order and ledgers for the purchase tests."""

from datetime import datetime

from models.betting.purchase_ledger import JST, append_entries, new_ledger, parse_bet

# Saturday 2026-12-26, Kokura, race 11.
RACE_ID = "2026122610010111"
OTHER_RACE_ID = "2026122610010110"
NOW = datetime(2026, 12, 26, 15, 0, tzinfo=JST)
BETS = ["win:03:100", "quinella:03-07:200", "quinella_place:02-07:100", "trio:01-03-07:300"]


def ledger_bytes(*bets: str, confirmed: datetime = NOW) -> bytes:
    """Return a ledger with ``<race_id>:<type>:<selection>:<yen>`` bets and a confirmation."""
    purchases = [parse_bet(text, recorded_at=confirmed) for text in bets]
    return append_entries(new_ledger(), purchases, confirmed_at=confirmed)
