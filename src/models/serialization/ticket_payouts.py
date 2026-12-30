"""Read one stored payout row for the eight bet types of the purchase ledger (ADR-066).

The finalized ``NL_HR_PAY`` row and the provisional ``RT_HR_PAY`` row have the same columns.
Payouts are whole yen for a 100-yen ticket, and a selection is written as in the ledger
(``03-07``; brackets ``01-08``). ``final_odds_observations`` reads the same rows as odds for
the backtests and stays separate.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

PAYOUT_TABLE: Final = "NL_HR_PAY"
_HORSES = 28
_BRACKETS = 8


@dataclass(frozen=True)
class _Pool:
    """Locate one bet type in a payout row."""

    flag: int
    prefix: str
    key: str
    slots: int
    numbers: int
    ordered: bool = False
    digits: int = 2


# The flag numbers follow the column comments of JVLinkToSQLite's ``NL_HR_PAY`` definition;
# flag 5 and the ``PayReserved1`` columns belong to no bet type.
_POOLS: Final[Mapping[str, _Pool]] = MappingProxyType(
    {
        "win": _Pool(0, "PayTansyo", "Umaban", 3, 1),
        "place": _Pool(1, "PayFukusyo", "Umaban", 5, 1),
        "bracket_quinella": _Pool(2, "PayWakuren", "Umaban", 3, 2, digits=1),
        "quinella": _Pool(3, "PayUmaren", "Kumi", 3, 2),
        "quinella_place": _Pool(4, "PayWide", "Kumi", 7, 2),
        "exacta": _Pool(6, "PayUmatan", "Kumi", 6, 2, ordered=True),
        "trio": _Pool(7, "PaySanrenpuku", "Kumi", 3, 3),
        "trifecta": _Pool(8, "PaySanrentan", "Kumi", 6, 3, ordered=True),
    }
)
PAYOUT_BET_TYPES: Final = tuple(_POOLS)


@dataclass(frozen=True)
class TicketPayouts:
    """Hold one race's payouts and refunds, by ledger bet type and selection.

    ``unsettleable`` lists the bet types with a special payout or without a valid result:
    no stored row shows how their amounts are written.
    """

    paid: Mapping[str, Mapping[str, int]]
    unsettleable: frozenset[str]
    refunded_horses: frozenset[str]
    refunded_brackets: frozenset[str]
    # Brackets whose ticket on two horses of that bracket is refunded.
    refunded_same_brackets: frozenset[str]


def read_ticket_payouts(row: Mapping[str, object]) -> TicketPayouts:
    """Return the payouts and refunds of one race's payout row.

    Raises:
        ValueError: If a flag, a selection or an amount is missing or malformed.
    """
    unsettleable = frozenset(
        name
        for name, pool in _POOLS.items()
        # Both flags are read, so that a malformed one is never overlooked.
        if any([_flag(row, f"{kind}{pool.flag}") for kind in ("TokubaraiFlag", "FuseirituFlag")])
    )
    return TicketPayouts(
        # How a special payout fills its columns is unknown, so they are not read: they must
        # not make the race's other bet types unreadable.
        paid=MappingProxyType(
            {
                name: _paid(row, pool) if name not in unsettleable else MappingProxyType({})
                for name, pool in _POOLS.items()
            }
        ),
        unsettleable=unsettleable,
        refunded_horses=_flagged(row, "HenkanUma", _HORSES),
        refunded_brackets=_flagged(row, "HenkanWaku", _BRACKETS),
        refunded_same_brackets=_flagged(row, "HenkanDoWaku", _BRACKETS),
    )


def _paid(row: Mapping[str, object], pool: _Pool) -> Mapping[str, int]:
    paid: dict[str, int] = {}
    for slot in range(pool.slots):
        name = f"{pool.prefix}{slot}"
        code, amount = row.get(f"{name}{pool.key}"), row.get(f"{name}Pay")
        if _unused(code):
            if not _unused(amount):
                raise ValueError(f"{name}: payout without a selection")
            continue
        selection = _selection(code, pool, name)
        if selection in paid:
            raise ValueError(f"{name}: duplicate selection")
        if not isinstance(amount, str) or re.fullmatch(r"[0-9]{9}", amount) is None:
            raise ValueError(f"{name}: payout must be a nine-digit amount")
        if int(amount) == 0:
            raise ValueError(f"{name}: payout must be positive")
        paid[selection] = int(amount)
    return MappingProxyType(paid)


def _selection(code: object, pool: _Pool, name: str) -> str:
    width = pool.numbers * pool.digits
    if not isinstance(code, str) or re.fullmatch(rf"[0-9]{{{width}}}", code) is None:
        raise ValueError(f"{name}: invalid selection")
    numbers = [int(code[start : start + pool.digits]) for start in range(0, width, pool.digits)]
    if 0 in numbers or (not pool.ordered and numbers != sorted(numbers)):
        raise ValueError(f"{name}: invalid selection")
    return "-".join(f"{number:02d}" for number in numbers)


def _flagged(row: Mapping[str, object], prefix: str, count: int) -> frozenset[str]:
    return frozenset(f"{i + 1:02d}" for i in range(count) if _flag(row, f"{prefix}{i}"))


def _flag(row: Mapping[str, object], name: str) -> bool:
    value = row.get(name)
    if value not in ("0", "1"):
        raise ValueError(f"{name} must be 0 or 1")
    return value == "1"


def _unused(value: object) -> bool:
    return value is None or (isinstance(value, str) and value.strip(" 0") == "")


__all__ = ["PAYOUT_BET_TYPES", "PAYOUT_TABLE", "TicketPayouts", "read_ticket_payouts"]
