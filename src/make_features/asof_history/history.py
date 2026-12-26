"""Select which past rows a race day may see, and aggregate them without a loop.

Only this module turns the result delay into a day; callers never add it themselves.
Race-level helpers skip missing values, as every calculation of this package does.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import numpy.typing as npt

from make_features.asof_history.contract import RESULT_DELAY_DAYS

type FloatArray = npt.NDArray[np.float64]
type IntArray = npt.NDArray[np.int64]
type BoolArray = npt.NDArray[np.bool_]

# Key and day fit one sortable code: ``key * DAY_SPAN + day``.
DAY_SPAN = 100_000
_USABLE_AFTER_DAYS = RESULT_DELAY_DAYS + 1


def first_usable_day(race_day: IntArray) -> IntArray:
    """Return the first day that may use the results of a race day.

    A result is usable from midnight after the whole delay, like ``result_boundary``.
    """
    return race_day + _USABLE_AFTER_DAYS


def last_usable_day(day: IntArray) -> IntArray:
    """Return the last race day whose results a race on ``day`` may use."""
    return day - _USABLE_AFTER_DAYS


def group_sum(values: FloatArray, group: IntArray, count: int) -> FloatArray:
    """Sum the finite values of each group; an empty group sums to zero."""
    finite = np.isfinite(values)
    return np.bincount(group[finite], weights=values[finite], minlength=count)


def group_mean(values: FloatArray, group: IntArray, count: int) -> FloatArray:
    """Average the finite values of each group; an empty group is missing."""
    finite = np.isfinite(values)
    size = np.bincount(group[finite], minlength=count)
    total = np.bincount(group[finite], weights=values[finite], minlength=count)
    result = np.full(count, np.nan)
    np.divide(total, size, out=result, where=size > 0)
    return result


def group_median(values: FloatArray, group: IntArray, count: int) -> FloatArray:
    """Return the median of the finite values of each group."""
    finite = np.isfinite(values)
    kept, keys = values[finite], group[finite]
    order = np.lexsort((kept, keys))
    kept, keys = kept[order], keys[order]
    size = np.bincount(keys, minlength=count)
    start = np.cumsum(size) - size
    result = np.full(count, np.nan)
    present = size > 0
    low = start[present] + (size[present] - 1) // 2
    high = start[present] + size[present] // 2
    result[present] = (kept[low] + kept[high]) / 2
    return result


def combine_codes(parts: Sequence[IntArray]) -> IntArray:
    """Combine non-negative code arrays of equal length into one code per distinct tuple."""
    combined = parts[0]
    for part in parts[1:]:
        width = int(part.max()) + 1 if len(part) else 1
        _, inverse = np.unique(combined * width + part, return_inverse=True)
        combined = inverse.astype(np.int64)
    return combined


class PastStarts:
    """Index the visible past starts of each row by one key, in time order."""

    def __init__(
        self, *, key: IntArray, lookup: IntArray, day: IntArray, is_start: BoolArray
    ) -> None:
        """Sort the starts by key and day.

        ``key`` files each start; ``lookup`` is the key each row asks for. They differ
        only for the jockey, whose card name can change before the race.
        """
        rows = np.flatnonzero(is_start)
        code = key[rows] * DAY_SPAN + day[rows]
        order = np.argsort(code, kind="stable")
        self._rows = rows[order]
        self._codes = code[order]
        self._lookup = lookup
        self._day = day
        self._last = np.searchsorted(
            self._codes, lookup * DAY_SPAN + last_usable_day(day), side="right"
        )
        self._first = np.searchsorted(self._codes, lookup * DAY_SPAN, side="left")

    @property
    def count(self) -> IntArray:
        """Return how many past starts each row can see."""
        return np.asarray(np.maximum(self._last - self._first, 0), dtype=np.int64)

    def lag(self, values: npt.NDArray[np.generic], steps: int) -> FloatArray:
        """Return a value of the ``steps``-th most recent visible start, or missing."""
        position = self._last - steps
        seen = position >= self._first
        result = np.full(len(self._last), np.nan)
        result[seen] = values[self._rows[position[seen]]]
        return result

    def lag_code(self, codes: IntArray, steps: int) -> IntArray:
        """Return a code of the ``steps``-th most recent visible start, or -1."""
        position = self._last - steps
        seen = position >= self._first
        result = np.full(len(self._last), -1, dtype=np.int64)
        result[seen] = codes[self._rows[position[seen]]]
        return result

    def window_mean(
        self, values: FloatArray, *, days: int, prior: float
    ) -> tuple[FloatArray, IntArray]:
        """Shrink the mean over the last ``days`` days towards zero; return it and the count."""
        start_day = np.maximum(self._day - days, 0)
        low = np.searchsorted(self._codes, self._lookup * DAY_SPAN + start_day, side="left")
        high = np.maximum(self._last, low)
        ordered = values[self._rows]
        finite = np.isfinite(ordered)
        total = np.concatenate(([0.0], np.cumsum(np.where(finite, ordered, 0.0))))
        size = np.concatenate(([0], np.cumsum(finite, dtype=np.int64)))
        count = size[high] - size[low]
        return (total[high] - total[low]) / (count + prior), count
