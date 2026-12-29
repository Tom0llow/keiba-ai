"""Fix the order of the pairs and triples of one race's runners.

Every stored list of combinations follows this order. Runners are positions in rising
horse-number order, so the first pair is the two lowest numbers. numpy only; no I/O.
"""

from __future__ import annotations

from functools import cache
from itertools import combinations, permutations

import numpy as np

from make_features.asof_history.history import IntArray


@cache
def runner_pairs(size: int) -> tuple[IntArray, IntArray]:
    """Return the two positions of every pair of ``size`` runners, in dictionary order."""
    low, high = _positions(size, 2)
    return low, high


@cache
def runner_trios(size: int) -> tuple[IntArray, IntArray, IntArray]:
    """Return the three positions of every triple of ``size`` runners, in dictionary order."""
    first, second, third = _positions(size, 3)
    return first, second, third


@cache
def pair_places(size: int) -> IntArray:
    """Return a table of the list position of each pair, whichever horse comes first."""
    return _places(size, runner_pairs(size))


@cache
def trio_places(size: int) -> IntArray:
    """Return a table of the list position of each triple, in any order of its horses."""
    return _places(size, runner_trios(size))


def _places(size: int, members: tuple[IntArray, ...]) -> IntArray:
    table = np.full((size,) * len(members), -1, dtype=np.int64)
    for order in permutations(members):
        table[order] = np.arange(len(members[0]))
    table.setflags(write=False)
    return table


def _positions(size: int, chosen: int) -> tuple[IntArray, ...]:
    table = np.array(list(combinations(range(size), chosen)), dtype=np.int64)
    columns = tuple(table.reshape(-1, chosen).T.copy())
    for column in columns:
        # The cache hands the same arrays to every caller.
        column.setflags(write=False)
    return columns


__all__ = ["pair_places", "runner_pairs", "runner_trios", "trio_places"]
