"""Hold the stage models' inputs, results and predictions as race-grouped arrays (ADR-062).

Inputs and results are separate types, so code that predicts never receives a result.
Rows are ordered by race identifier and horse number. LightGBM samples rows by position,
so this order is part of the model definition.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal, get_args

import numpy as np
import numpy.typing as npt

type FloatArray = npt.NDArray[np.float64]
type Float32Array = npt.NDArray[np.float32]
type IntArray = npt.NDArray[np.int64]
type BoolArray = npt.NDArray[np.bool_]

type Exclusion = Literal[
    "tied_first", "missing_final_odds", "tied_second_or_third", "missing_second_or_third"
]
EXCLUSIONS: Final[tuple[Exclusion, ...]] = get_args(Exclusion.__value__)
# Exclusions that also remove a race from the winner model.
WINNER_EXCLUSIONS: Final[tuple[Exclusion, ...]] = ("tied_first", "missing_final_odds")
MINIMUM_STAGE_RUNNERS: Final = 8


@dataclass(frozen=True)
class StageInputs:
    """Hold the features of complete races, without any result.

    Race-level fields have one value per race and ``offsets`` one more: race ``r`` owns the
    rows ``offsets[r]:offsets[r + 1]``. Missing features are NaN.
    """

    race_ids: tuple[str, ...]
    years: IntArray
    freeze_at: tuple[datetime, ...]
    offsets: IntArray
    horse_ids: tuple[str, ...]
    horse_numbers: IntArray
    features: Float32Array
    feature_names: tuple[str, ...]

    def __post_init__(self) -> None:
        """Validate the shapes and the row order."""
        races, rows = len(self.race_ids), len(self.horse_ids)
        if not races or list(self.race_ids) != sorted(set(self.race_ids)):
            raise ValueError("stage races must be unique and ordered by identifier")
        if self.years.shape != (races,) or len(self.freeze_at) != races:
            raise ValueError("stage race fields must have one value per race")
        if self.offsets.shape != (races + 1,) or self.offsets[0] != 0 or self.offsets[-1] != rows:
            raise ValueError("stage offsets must cover every row")
        if np.any(np.diff(self.offsets) < 3):
            raise ValueError("a stage race needs at least three runners")
        if self.horse_numbers.shape != (rows,):
            raise ValueError("stage horse numbers must have one value per row")
        rising = np.diff(self.horse_numbers) > 0
        rising[self.offsets[1:-1] - 1] = True
        if not np.all(rising):
            raise ValueError("stage rows must be ordered by horse number within a race")
        if self.features.dtype != np.float32 or self.features.shape != (
            rows,
            len(self.feature_names),
        ):
            raise ValueError("stage features must be a float32 matrix with one named column each")
        if len(set(self.feature_names)) != len(self.feature_names):
            raise ValueError("stage feature names must be unique")

    @property
    def sizes(self) -> IntArray:
        """Return the number of runners of each race."""
        return np.diff(self.offsets)

    def column(self, name: str) -> FloatArray:
        """Return one feature as float64."""
        if name not in self.feature_names:
            raise ValueError(f"stage inputs have no column {name!r}")
        return self.features[:, self.feature_names.index(name)].astype(np.float64)


@dataclass(frozen=True)
class StageLabels:
    """Hold the results of the races of one ``StageInputs``, in the same order.

    ``finish_positions`` is zero for a horse without one and ``final_win_odds`` NaN for a
    horse that did not start. ``exclusions`` holds the first reason why a race cannot train
    or score the place stages, or None.
    """

    race_ids: tuple[str, ...]
    offsets: IntArray
    label_usable_after: tuple[datetime, ...]
    finish_positions: IntArray
    final_win_odds: FloatArray
    exclusions: tuple[Exclusion | None, ...]

    @classmethod
    def from_results(
        cls,
        race_ids: tuple[str, ...],
        offsets: IntArray,
        label_usable_after: tuple[datetime, ...],
        finish_positions: IntArray,
        final_win_odds: FloatArray,
    ) -> StageLabels:
        """Classify every race while building the labels."""
        races, rows = len(race_ids), int(offsets[-1])
        if offsets.shape != (races + 1,) or len(label_usable_after) != races:
            raise ValueError("stage label race fields must have one value per race")
        if finish_positions.shape != (rows,) or final_win_odds.shape != (rows,):
            raise ValueError("stage labels must have one value per row")
        starts = offsets[:-1]
        first, second, third = (
            np.add.reduceat((finish_positions == place).astype(np.int64), starts)
            for place in (1, 2, 3)
        )
        if np.any(first == 0):
            raise ValueError("every labeled stage race needs a winner")
        priced = np.isfinite(final_win_odds) & (final_win_odds > 0)
        unpriced = np.add.reduceat((~priced).astype(np.int64), starts)
        # Two horses tied for second leave no third; only another gap means a lost position.
        tied = (second > 1) | (third > 1)
        reasons: Mapping[Exclusion, BoolArray] = {
            "tied_first": first > 1,
            "missing_final_odds": unpriced > 0,
            "tied_second_or_third": tied,
            "missing_second_or_third": ~tied & ((second == 0) | (third == 0)),
        }
        exclusions: list[Exclusion | None] = [None] * races
        for reason in reversed(EXCLUSIONS):
            for race in np.flatnonzero(reasons[reason]).tolist():
                exclusions[race] = reason
        return cls(
            race_ids,
            offsets,
            label_usable_after,
            finish_positions,
            final_win_odds,
            tuple(exclusions),
        )

    @property
    def winner_races(self) -> BoolArray:
        """Mark the races that can train and score the winner model."""
        return np.array([reason not in WINNER_EXCLUSIONS for reason in self.exclusions])

    @property
    def place_races(self) -> BoolArray:
        """Mark the races with one winner, one second and one third, of any field size."""
        return np.array([reason is None for reason in self.exclusions])

    @property
    def stage_races(self) -> BoolArray:
        """Mark the races that train the place stages: eight runners or more."""
        return self.place_races & (np.diff(self.offsets) >= MINIMUM_STAGE_RUNNERS)


@dataclass(frozen=True)
class WinnerOutputs:
    """Hold the winner model's prediction of each row."""

    log_market_share: FloatArray
    log_win: FloatArray
    final_win_odds: FloatArray


@dataclass(frozen=True)
class PlaceOutputs:
    """Hold the blended win probability and the place scores of each row.

    ``second_scores`` has one matrix per race: row ``i`` scores every runner as the second
    behind the winner ``i``, and the diagonal is NaN.
    """

    win: FloatArray
    third_scores: FloatArray
    second_scores: tuple[Float32Array, ...]


def rows_of_races(offsets: IntArray, races: Sequence[int] | IntArray) -> IntArray:
    """Return the row indexes of the given races, race by race."""
    chosen = np.asarray(races, dtype=np.int64)
    sizes = offsets[chosen + 1] - offsets[chosen]
    if not len(chosen):
        return np.empty(0, dtype=np.int64)
    ends = np.cumsum(sizes)
    first = np.repeat(offsets[chosen] - (ends - sizes), sizes)
    return np.asarray(np.arange(ends[-1]) + first, dtype=np.int64)


def offsets_of_sizes(sizes: IntArray) -> IntArray:
    """Return race offsets for contiguous groups of the given sizes."""
    return np.concatenate((np.zeros(1, dtype=np.int64), np.cumsum(sizes, dtype=np.int64)))


__all__ = [
    "EXCLUSIONS",
    "MINIMUM_STAGE_RUNNERS",
    "Exclusion",
    "PlaceOutputs",
    "StageInputs",
    "StageLabels",
    "WinnerOutputs",
    "offsets_of_sizes",
    "rows_of_races",
]
