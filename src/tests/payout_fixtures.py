"""Build synthetic payout rows with the columns of ``NL_HR_PAY`` that ADR-066 reads."""

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime

from models.betting.purchase_ledger import LedgerBetType, Purchase, parse_bet

KEYS = ("idYear", "idMonthDay", "idJyoCD", "idKaiji", "idNichiji", "idRaceNum")
# Column prefix, selection suffix, slots and width of the unused selection.
_POOLS = {
    "win": ("PayTansyo", "Umaban", 3, 2),
    "place": ("PayFukusyo", "Umaban", 5, 2),
    "bracket_quinella": ("PayWakuren", "Umaban", 3, 2),
    "quinella": ("PayUmaren", "Kumi", 3, 4),
    "quinella_place": ("PayWide", "Kumi", 7, 4),
    "exacta": ("PayUmatan", "Kumi", 6, 4),
    "trio": ("PaySanrenpuku", "Kumi", 3, 6),
    "trifecta": ("PaySanrentan", "Kumi", 6, 6),
}
# Horses 7, 3 and 12 of brackets 4, 2 and 6 finish first, second and third.
NORMAL: Mapping[str, Mapping[str, int]] = {
    "win": {"07": 480},
    "place": {"07": 180, "03": 230, "12": 350},
    "bracket_quinella": {"24": 900},
    "quinella": {"0307": 1200},
    "quinella_place": {"0307": 460, "0712": 800, "0312": 1010},
    "exacta": {"0703": 2100},
    "trio": {"030712": 3450},
    "trifecta": {"070312": 15600},
}


def payout_row(
    race_id: str,
    *,
    kubun: str = "2",
    paid: Mapping[str, Mapping[str, int]] = NORMAL,
    refunded: Iterable[int] = (),
    refunded_brackets: Iterable[int] = (),
    refunded_same_brackets: Iterable[int] = (),
    flags: Iterable[str] = (),
) -> dict[str, object]:
    """Return one race's payout row; ``flags`` names the raised special-case columns."""
    row: dict[str, object] = {
        **dict(zip(KEYS, _key(race_id), strict=True)),
        "headDataKubun": kubun,
        **{f"{kind}{i}": "0" for kind in ("TokubaraiFlag", "FuseirituFlag") for i in range(9)},
        **{f"HenkanUma{i}": "1" if i + 1 in set(refunded) else "0" for i in range(28)},
        **{f"HenkanWaku{i}": "1" if i + 1 in set(refunded_brackets) else "0" for i in range(8)},
        **{
            f"HenkanDoWaku{i}": "1" if i + 1 in set(refunded_same_brackets) else "0"
            for i in range(8)
        },
    }
    for name, (prefix, key, slots, width) in _POOLS.items():
        payouts = list(paid.get(name, {}).items())
        assert len(payouts) <= slots
        for slot in range(slots):
            code, yen = payouts[slot] if slot < len(payouts) else ("0" * width, None)
            row[f"{prefix}{slot}{key}"] = code
            row[f"{prefix}{slot}Pay"] = "" if yen is None else f"{yen:09d}"
    for flag in flags:
        assert flag in row
        row[flag] = "1"
    return row


def purchase(race_id: str, bet_type: LedgerBetType, selection: str, stake: int = 100) -> Purchase:
    """Return one recorded purchase."""
    return parse_bet(
        f"{race_id}:{bet_type}:{selection}:{stake}", recorded_at=datetime(2027, 1, 1, tzinfo=UTC)
    )


def _key(race_id: str) -> tuple[str, ...]:
    return (race_id[:4], race_id[4:8], *(race_id[i : i + 2] for i in range(8, 16, 2)))
