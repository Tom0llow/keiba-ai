"""Decode one year's final odds and payouts of the win, quinella, wide and trio pools.

These are results: only label tables may hold them. The final odds count only when the
race has exactly one row that JRA marked final; payouts count only when the race can be
settled (ADR-043 decision 6). Pure conversion of nullable-string Arrow columns; no I/O.

``models.serialization.final_odds_observations`` reads the same payout rows one Python
dictionary at a time for the operating PL path, and stays separate from this one.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal, get_args

import numpy as np
import pyarrow as pa

from make_features.asof_history.combinations import runner_pairs, runner_trios
from make_features.asof_history.contract import RUNNER_SLOTS
from make_features.asof_history.history import BoolArray, FloatArray, IntArray
from make_features.asof_history.source import (
    KEY_COLUMNS,
    QUINELLA_PAIRS,
    parse_digits,
    race_identities,
)

type PayoutStatus = Literal[
    "final",
    "payout_missing",
    "payout_ambiguous",
    "payout_not_final",
    "special_payout",
    "unestablished",
    "refund_mismatch",
]
PAYOUT_STATUSES: Final[tuple[PayoutStatus, ...]] = get_args(PayoutStatus.__value__)

_QUINELLA: Final = "NL_O2_ODDS_UMAREN"
_WIDE: Final = "NL_O3_ODDS_WIDE"
_TRIO_STATUS: Final = "NL_O5_ODDS_SANREN"
_TRIO: Final = "NL_O5_OddsSanrenInfo"
_PAYOUT: Final = "NL_HR_PAY"
_PAIRS = range(len(QUINELLA_PAIRS))
_FLAGS = range(9)
_REFUND_SLOTS = 28
# The raw column prefix, the key suffix and the number of payout slots of each pool.
_POOLS: Final = {
    "win": ("PayTansyo", "Umaban", 3),
    "quinella": ("PayUmaren", "Kumi", 3),
    "wide": ("PayWide", "Kumi", 7),
    "trio": ("PaySanrenpuku", "Kumi", 3),
}
RESULT_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        _QUINELLA: (
            *KEY_COLUMNS,
            "headDataKubun",
            *(f"OddsUmarenInfo{pair}{name}" for pair in _PAIRS for name in ("Kumi", "Odds")),
        ),
        _WIDE: (
            *KEY_COLUMNS,
            "headDataKubun",
            *(
                f"OddsWideInfo{pair}{name}"
                for pair in _PAIRS
                for name in ("Kumi", "OddsLow", "OddsHigh")
            ),
        ),
        # The trio odds have one row per combination and no status of their own.
        _TRIO_STATUS: (*KEY_COLUMNS, "headDataKubun"),
        _TRIO: (*KEY_COLUMNS, "OddsSanrenInfoKumi", "OddsSanrenInfoOdds"),
        _PAYOUT: (
            *KEY_COLUMNS,
            "headDataKubun",
            *(f"{name}{flag}" for name in ("TokubaraiFlag", "FuseirituFlag") for flag in _FLAGS),
            *(f"HenkanUma{slot}" for slot in range(_REFUND_SLOTS)),
            *(
                f"{prefix}{slot}{name}"
                for prefix, key, slots in _POOLS.values()
                for slot in range(slots)
                for name in (key, "Pay")
            ),
        ),
    }
)
_FINAL_ODDS = 5
_FINAL_PAYOUT = 2
_PAIR_CODES = np.array([low * 100.0 + high for low, high in QUINELLA_PAIRS])
# The code of a pair or trio is its horse numbers in base 100, in rising order.
_BASE = 100


@dataclass(frozen=True)
class RaceCombinations:
    """Hold one race's results, aligned with its runners and their combinations.

    Odds are NaN when missing. A payout is the return on a stake of one, and zero when
    nothing was won: the ticket lost, or a horse in it never started and the stake came
    back. All four payout arrays are None unless ``payout_status`` is ``final``.
    ``unlisted_payouts`` counts paid combinations that name a horse outside the runners.
    """

    payout_status: PayoutStatus
    unlisted_payouts: int
    final_quinella: FloatArray
    final_wide_low: FloatArray
    final_wide_high: FloatArray
    final_trio: FloatArray
    win_payouts: FloatArray | None
    quinella_payouts: FloatArray | None
    wide_payouts: FloatArray | None
    trio_payouts: FloatArray | None


@dataclass(frozen=True)
class _Paid:
    """Hold the paid codes and returns of one pool; an unused slot has code zero."""

    codes: IntArray
    returns: FloatArray


@dataclass(frozen=True)
class CombinationResults:
    """Hold the decoded results of one period, looked up by race."""

    _quinella_rows: Mapping[str, int]
    _quinella: FloatArray
    _wide_rows: Mapping[str, int]
    _wide_low: FloatArray
    _wide_high: FloatArray
    _trio: Mapping[str, tuple[IntArray, FloatArray]]
    _payout_rows: Mapping[str, tuple[int, ...]]
    _payout_final: BoolArray
    _special: BoolArray
    _unestablished: BoolArray
    _refunded: BoolArray
    _paid: Mapping[str, _Paid]

    def of_race(self, race_id: str, numbers: IntArray, started: BoolArray) -> RaceCombinations:
        """Return the results of one race for its runners, in rising horse-number order.

        ``started`` marks the runners that took part. It must agree with the horses whose
        stakes were refunded, because a refunded ticket is told from a lost one by it.
        """
        if np.any(np.diff(numbers) <= 0) or numbers[0] < 1 or numbers[-1] > RUNNER_SLOTS:
            raise ValueError(f"race {race_id}: runners must have rising horse numbers")
        pairs, trios = runner_pairs(len(numbers)), runner_trios(len(numbers))
        low, high = (numbers[part] for part in pairs)
        slots = np.searchsorted(_PAIR_CODES, low * _BASE + high)
        missing = np.full(len(low), np.nan)
        quinella = self._quinella_rows.get(race_id)
        wide = self._wide_rows.get(race_id)
        trio_codes = _codes(numbers, trios)
        listed_codes, listed_odds = self._trio.get(race_id, (np.zeros(0, np.int64), np.zeros(0)))
        status = self._status(race_id, numbers, started)
        results: dict[str, FloatArray | None] = dict.fromkeys(_POOLS)
        unlisted = 0
        if status == "final":
            (row,) = self._payout_rows[race_id]
            wanted = {
                "win": numbers,
                "quinella": low * _BASE + high,
                "wide": low * _BASE + high,
                "trio": trio_codes,
            }
            for pool, paid in self._paid.items():
                used = paid.codes[row] > 0
                codes, returns = paid.codes[row][used], paid.returns[row][used]
                results[pool] = _lookup(codes, returns, wanted[pool], 0.0)
                unlisted += int(np.count_nonzero(~np.isin(codes, wanted[pool])))
        return RaceCombinations(
            payout_status=status,
            unlisted_payouts=unlisted,
            final_quinella=missing if quinella is None else self._quinella[quinella][slots],
            final_wide_low=missing if wide is None else self._wide_low[wide][slots],
            final_wide_high=missing if wide is None else self._wide_high[wide][slots],
            final_trio=_lookup(listed_codes, listed_odds, trio_codes, np.nan),
            win_payouts=results["win"],
            quinella_payouts=results["quinella"],
            wide_payouts=results["wide"],
            trio_payouts=results["trio"],
        )

    def _status(self, race_id: str, numbers: IntArray, started: BoolArray) -> PayoutStatus:
        rows = self._payout_rows.get(race_id, ())
        if not rows:
            return "payout_missing"
        if len(rows) > 1:
            return "payout_ambiguous"
        (row,) = rows
        if not self._payout_final[row]:
            return "payout_not_final"
        if self._special[row]:
            return "special_payout"
        if self._unestablished[row]:
            return "unestablished"
        if np.any(self._refunded[row][numbers - 1] == started):
            return "refund_mismatch"
        return "final"


def decode_combination_results(tables: Mapping[str, pa.Table]) -> CombinationResults:
    """Decode the tables named by ``RESULT_COLUMNS``.

    Raises:
        ValueError: If a race key, a combination code or a payout is malformed, or if the
            trio odds of a race name a combination twice.
    """
    quinella, wide, payout = tables[_QUINELLA], tables[_WIDE], tables[_PAYOUT]
    payout_rows: dict[str, tuple[int, ...]] = {}
    for row, race_id in enumerate(race_identities(payout).tolist()):
        payout_rows[race_id] = (*payout_rows.get(race_id, ()), row)
    _require_pair_codes(quinella, "OddsUmarenInfo")
    _require_pair_codes(wide, "OddsWideInfo")
    return CombinationResults(
        _quinella_rows=_final_rows(quinella),
        _quinella=_odds(quinella, "OddsUmarenInfo", "Odds"),
        _wide_rows=_final_rows(wide),
        _wide_low=_odds(wide, "OddsWideInfo", "OddsLow"),
        _wide_high=_odds(wide, "OddsWideInfo", "OddsHigh"),
        _trio=_trio_odds(tables[_TRIO], _final_rows(tables[_TRIO_STATUS])),
        _payout_rows=payout_rows,
        _payout_final=parse_digits(payout["headDataKubun"]) == _FINAL_PAYOUT,
        _special=_any_flag(payout, "TokubaraiFlag"),
        _unestablished=_any_flag(payout, "FuseirituFlag"),
        _refunded=_stack(payout, [f"HenkanUma{slot}" for slot in range(_REFUND_SLOTS)]) == 1,
        _paid={
            pool: _paid(payout, prefix, key, slots) for pool, (prefix, key, slots) in _POOLS.items()
        },
    )


def _final_rows(table: pa.Table) -> dict[str, int]:
    """Return the row of every race that has exactly one, and that one final."""
    race_ids = race_identities(table).tolist()
    final = parse_digits(table["headDataKubun"]) == _FINAL_ODDS
    repeated = {race_id for race_id, count in Counter(race_ids).items() if count > 1}
    return {
        race_id: row
        for row, race_id in enumerate(race_ids)
        if final[row] and race_id not in repeated
    }


def _trio_odds(
    table: pa.Table, final_rows: Mapping[str, int]
) -> dict[str, tuple[IntArray, FloatArray]]:
    race_ids = race_identities(table)
    if not len(race_ids):
        return {}
    race = race_ids.astype(np.int64)
    codes = np.nan_to_num(parse_digits(table["OddsSanrenInfoKumi"])).astype(np.int64)
    odds = _positive(parse_digits(table["OddsSanrenInfoOdds"]) / 10)
    # A race with fewer runners than slots repeats an empty combination.
    kept = np.flatnonzero(codes > 0)
    kept = kept[np.lexsort((codes[kept], race[kept]))]
    race, codes, odds = race[kept], codes[kept], odds[kept]
    if np.any((race[1:] == race[:-1]) & (codes[1:] == codes[:-1])):
        raise ValueError("final trio odds name a combination twice")
    starts = np.flatnonzero(np.concatenate(([True], race[1:] != race[:-1])))
    stops = np.append(starts[1:], len(race))
    return {
        race_id: (codes[start:stop], odds[start:stop])
        for race_id, start, stop in zip(
            race_ids[kept[starts]].tolist(), starts.tolist(), stops.tolist(), strict=True
        )
        if race_id in final_rows
    }


def _paid(table: pa.Table, prefix: str, key: str, slots: int) -> _Paid:
    codes = np.nan_to_num(_stack(table, [f"{prefix}{slot}{key}" for slot in range(slots)]))
    amounts = np.nan_to_num(_stack(table, [f"{prefix}{slot}Pay" for slot in range(slots)]))
    if np.any((codes > 0) != (amounts > 0)):
        raise ValueError(f"{prefix}: a payout and its combination must come together")
    ordered = np.sort(codes, axis=1)
    if np.any((ordered[:, 1:] == ordered[:, :-1]) & (ordered[:, 1:] > 0)):
        raise ValueError(f"{prefix}: a combination is paid twice")
    # The raw amount is the return in yen on a stake of 100 yen.
    return _Paid(codes.astype(np.int64), amounts / 100)


def _codes(numbers: IntArray, positions: tuple[IntArray, ...]) -> IntArray:
    codes = np.zeros(len(positions[0]), dtype=np.int64)
    for part in positions:
        codes = codes * _BASE + numbers[part]
    return codes


def _lookup(codes: IntArray, values: FloatArray, wanted: IntArray, other: float) -> FloatArray:
    """Return the value of each wanted code, or ``other`` for an unlisted one."""
    result = np.full(len(wanted), other)
    if len(codes):
        order = np.argsort(codes)
        position = np.minimum(np.searchsorted(codes[order], wanted), len(codes) - 1)
        found = codes[order][position] == wanted
        result[found] = values[order][position[found]]
    return result


def _require_pair_codes(table: pa.Table, prefix: str) -> None:
    codes = np.nan_to_num(_stack(table, [f"{prefix}{pair}Kumi" for pair in _PAIRS]))
    if np.any((codes != 0) & (codes != _PAIR_CODES)):
        raise ValueError(f"{prefix}: a pair is not in its fixed slot")


def _odds(table: pa.Table, prefix: str, name: str) -> FloatArray:
    return _positive(_stack(table, [f"{prefix}{pair}{name}" for pair in _PAIRS]) / 10)


def _positive(values: FloatArray) -> FloatArray:
    return np.where(values > 0, values, np.nan)


def _any_flag(table: pa.Table, prefix: str) -> BoolArray:
    flags = np.nan_to_num(_stack(table, [f"{prefix}{flag}" for flag in _FLAGS]))
    return np.asarray(np.any(flags > 0, axis=1), dtype=np.bool_)


def _stack(table: pa.Table, names: list[str]) -> FloatArray:
    return np.stack([parse_digits(table[name]) for name in names], axis=1)


__all__ = [
    "PAYOUT_STATUSES",
    "RESULT_COLUMNS",
    "CombinationResults",
    "PayoutStatus",
    "RaceCombinations",
    "decode_combination_results",
]
