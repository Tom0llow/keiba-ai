"""Rate horses sequentially, with jockey, trainer and sire effects.

Each score updates a diagonal Gaussian state. A race is predicted from the state of its
day and updates that state only on the first later race day that may use its result.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from make_features.asof_history.contract import (
    RATING_MINIMUM_RUNNERS,
    RATING_SIRE_DRIFT,
    RATING_STAFF_DRIFT,
    RATING_VARIANCE_FLOOR,
    RatingSpec,
)
from make_features.asof_history.history import (
    BoolArray,
    FloatArray,
    IntArray,
    last_usable_day,
)


@dataclass(frozen=True)
class RatingKeys:
    """Hold race-contiguous rows: the day and the codes of every rated effect.

    ``card_jockey`` is the jockey a prediction may know; ``jockey`` rode the race.
    """

    race_start: IntArray
    day: IntArray
    horse: IntArray
    jockey: IntArray
    card_jockey: IntArray
    trainer: IntArray
    sire: IntArray


@dataclass(frozen=True)
class RatingValues:
    """Hold the state each row could see before its race."""

    mean: FloatArray
    variance: FloatArray
    jockey: FloatArray
    trainer: FloatArray


@dataclass(frozen=True)
class _Pending:
    day: int
    horse: IntArray
    jockey: IntArray
    trainer: IntArray
    sire: IntArray
    error: FloatArray
    precision: FloatArray
    horse_variance: FloatArray


class _State:
    def __init__(self, keys: RatingKeys, spec: RatingSpec) -> None:
        def size(*codes: IntArray) -> int:
            return max(int(code.max(initial=0)) for code in codes) + 1

        horses, jockeys = size(keys.horse), size(keys.jockey, keys.card_jockey)
        trainers, sires = size(keys.trainer), size(keys.sire)
        self.spec = spec
        self.horse_mean = np.zeros(horses)
        self.horse_variance = np.full(horses, spec.horse_variance)
        self.last_day = np.full(horses, np.iinfo(np.int64).min, dtype=np.int64)
        self.jockey_mean = np.zeros(jockeys)
        self.jockey_variance = np.full(jockeys, spec.jockey_variance)
        self.trainer_mean = np.zeros(trainers)
        self.trainer_variance = np.full(trainers, spec.trainer_variance)
        self.sire_mean = np.zeros(sires)
        self.sire_variance = np.full(sires, spec.sire_variance)

    def unrated(self, horse: IntArray) -> BoolArray:
        return np.asarray(self.last_day[horse] == np.iinfo(np.int64).min, dtype=np.bool_)

    def apply(self, item: _Pending) -> None:
        """Update every effect from one race; repeated trainers and sires all count."""
        weight = item.precision
        error = item.error - (weight * item.error).sum() / weight.sum()
        first = self.unrated(item.horse)

        gain = item.horse_variance * weight
        prior = np.where(first, self.sire_mean[item.sire], self.horse_mean[item.horse])
        self.horse_mean[item.horse] = prior + gain * error
        self.horse_variance[item.horse] = item.horse_variance * (1 - gain)
        self.last_day[item.horse] = item.day

        spec = self.spec
        for mean, variance, codes, drift, used in (
            (
                self.jockey_mean,
                self.jockey_variance,
                item.jockey,
                spec.jockey_variance * RATING_STAFF_DRIFT,
                1.0,
            ),
            (
                self.trainer_mean,
                self.trainer_variance,
                item.trainer,
                spec.trainer_variance * RATING_STAFF_DRIFT,
                1.0,
            ),
            (
                self.sire_mean,
                self.sire_variance,
                item.sire,
                spec.sire_variance * RATING_SIRE_DRIFT,
                # A sire learns only from horses that had no rating of their own.
                first.astype(np.float64),
            ),
        ):
            gain = variance[codes] * weight * used
            np.add.at(mean, codes, gain * error)
            np.multiply.at(variance, codes, 1 - gain)
            distinct = np.unique(codes)
            variance[distinct] = np.maximum(variance[distinct] + drift, RATING_VARIANCE_FLOOR)


def rate(keys: RatingKeys, spec: RatingSpec, score: FloatArray, used: BoolArray) -> RatingValues:
    """Return the visible state of every row; only ``used`` finite scores update it."""
    rows = len(keys.horse)
    result = RatingValues(*(np.full(rows, np.nan) for _ in range(4)))
    usable = used & np.isfinite(score)
    bounds = np.append(keys.race_start, rows)
    usable_through = last_usable_day(keys.day)
    state = _State(keys, spec)
    pending: deque[_Pending] = deque()
    for start, stop in pairwise(bounds):
        while pending and pending[0].day <= usable_through[start]:
            state.apply(pending.popleft())
        rows_of_race = slice(start, stop)
        day = int(keys.day[start])
        horse, sire = keys.horse[rows_of_race], keys.sire[rows_of_race]
        jockey, trainer = keys.jockey[rows_of_race], keys.trainer[rows_of_race]
        first = state.unrated(horse)
        mean = np.where(first, state.sire_mean[sire], state.horse_mean[horse])
        idle = np.where(first, 0, day - np.where(first, 0, state.last_day[horse]))
        variance = np.where(
            first,
            spec.horse_variance,
            np.minimum(state.horse_variance[horse] + spec.daily_drift * idle, spec.horse_variance),
        )
        result.mean[rows_of_race] = mean
        result.variance[rows_of_race] = variance
        result.jockey[rows_of_race] = state.jockey_mean[keys.card_jockey[rows_of_race]]
        result.trainer[rows_of_race] = state.trainer_mean[trainer]
        chosen = usable[rows_of_race]
        if np.count_nonzero(chosen) < RATING_MINIMUM_RUNNERS:
            continue
        expected = mean + state.jockey_mean[jockey] + state.trainer_mean[trainer]
        spread = (
            variance + state.jockey_variance[jockey] + state.trainer_variance[trainer] + spec.noise
        )
        pending.append(
            _Pending(
                day,
                horse[chosen],
                jockey[chosen],
                trainer[chosen],
                sire[chosen],
                (score[rows_of_race] - expected)[chosen],
                1 / spread[chosen],
                variance[chosen],
            )
        )
    return result
