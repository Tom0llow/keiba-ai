"""Convert the combination tables of the as-of datamart into arrays ordered by race."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from models.dataset.combination_arrays import (
    PAID_POOLS,
    CombinationOutcomes,
    QuinellaQuotes,
    require_lengths,
)
from models.dataset.stage_arrays import FloatArray, IntArray


def quinella_quotes_from_table(
    table: pa.Table, race_ids: Sequence[str], sizes: IntArray
) -> QuinellaQuotes:
    """Return the freeze-time odds of the given races, in their order.

    Raises:
        ValueError: If the table holds other races or a list does not fit its runners.
    """
    table = _ordered(table, race_ids)
    odds = _complete(split_lists(table["odds"]))
    require_lengths("quinella", odds, sizes)
    return QuinellaQuotes(tuple(race_ids), odds)


def combination_outcomes_from_table(
    table: pa.Table, race_ids: Sequence[str], sizes: IntArray
) -> CombinationOutcomes:
    """Return the results of the given races, in their order.

    Raises:
        ValueError: If the table holds other races or a list does not fit its runners.
    """
    table = _ordered(table, race_ids)
    low, high = (
        _complete(split_lists(table[name])) for name in ("final_wide_low", "final_wide_high")
    )
    outcomes = CombinationOutcomes(
        race_ids=tuple(race_ids),
        payout_status=tuple(cast(list[str], table["payout_status"].to_pylist())),
        final_odds={
            "quinella": _complete(split_lists(table["final_quinella_odds"])),
            "wide": tuple(np.sqrt(a * b) for a, b in zip(low, high, strict=True)),
            "trio": _complete(split_lists(table["final_trio_odds"])),
        },
        payouts={pool: split_lists(table[f"{pool}_payouts"]) for pool in PAID_POOLS},
    )
    for pool, lists in (*outcomes.final_odds.items(), *outcomes.payouts.items()):
        require_lengths(pool, lists, sizes)
    return outcomes


def split_lists(column: pa.ChunkedArray) -> tuple[FloatArray | None, ...]:
    """Return one float64 array per list; a null element is NaN and a null list None."""
    lengths = pc.fill_null(pc.list_value_length(column), 0).to_numpy()
    flat = pc.list_flatten(column).to_numpy().astype(np.float64)
    parts = np.split(flat, np.cumsum(lengths)[:-1])
    present = column.is_valid().to_pylist()
    return tuple(part if known else None for part, known in zip(parts, present, strict=True))


def _complete(lists: tuple[FloatArray | None, ...]) -> tuple[FloatArray, ...]:
    if any(values is None for values in lists):
        raise ValueError("a race has no list of odds")
    return cast(tuple[FloatArray, ...], lists)


def _ordered(table: pa.Table, race_ids: Sequence[str]) -> pa.Table:
    """Return the rows of ``race_ids``, which must be exactly the races of the table."""
    names = np.asarray(table["race_id"].to_pylist(), dtype=np.str_)
    order = np.argsort(names, kind="stable")
    if names[order].tolist() != list(race_ids):
        raise ValueError("the combination table does not hold exactly the expected races")
    return table.take(pa.array(order))


__all__ = [
    "combination_outcomes_from_table",
    "quinella_quotes_from_table",
    "split_lists",
]
