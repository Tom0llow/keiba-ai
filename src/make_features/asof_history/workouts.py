"""Summarize workouts up to the day before a race, against the other horses of the day."""

from __future__ import annotations

import numpy as np

from make_features.asof_history.contract import (
    WORKOUT_BEST_DAYS,
    WORKOUT_BEST_SESSIONS,
    WORKOUT_WINDOWS,
)
from make_features.asof_history.history import (
    DAY_SPAN,
    FloatArray,
    IntArray,
    combine_codes,
    group_median,
)
from make_features.asof_history.source import WorkoutTable


def summarize_workouts(
    tag: str, sessions: WorkoutTable, horse: IntArray, day: IntArray
) -> dict[str, FloatArray]:
    """Return the workout columns of one table for each (horse, race day) row.

    The daily median of each training centre uses every horse, known or not.
    """
    first_day = int(sessions.day.min(initial=0))
    centre_day = combine_codes([sessions.day - first_day, sessions.centre])
    groups = int(centre_day.max(initial=0)) + 1
    known = np.flatnonzero(sessions.horse >= 0)
    order = known[np.lexsort((sessions.day[known], sessions.horse[known]))]
    code = sessions.horse[order] * DAY_SPAN + sessions.day[order]
    stop = np.searchsorted(code, horse * DAY_SPAN + day, side="left")
    result: dict[str, FloatArray] = {}

    def from_day(days: int) -> IntArray:
        return np.searchsorted(code, horse * DAY_SPAN + day - days, side="left")

    best_from = from_day(WORKOUT_BEST_DAYS)
    for suffix, times in (("t", sessions.total), ("l", sessions.last)):
        relative = (times - group_median(times, centre_day, groups)[centre_day])[order]
        total = np.concatenate(([0.0], np.cumsum(relative)))
        for name, days in WORKOUT_WINDOWS:
            start = from_day(days)
            count = stop - start
            result[f"{tag}_{name}_n"] = count.astype(np.float64)
            result[f"{tag}_{name}_{suffix}"] = np.divide(
                total[stop] - total[start],
                count,
                out=np.full(len(horse), np.nan),
                where=count > 0,
            )
        best = np.full(len(horse), np.nan)
        for step in range(1, WORKOUT_BEST_SESSIONS + 1):
            position = stop - step
            inside = position >= best_from
            best[inside] = np.fmin(best[inside], relative[position[inside]])
        result[f"{tag}_b14_{suffix}"] = best
        result[f"{tag}_dyr_{suffix}"] = best - result[f"{tag}_yr_{suffix}"]
    return result
