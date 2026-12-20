"""Calculate stable top-three Plackett--Luce probabilities and derivatives."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import combinations, pairwise, permutations
from numbers import Real

import numpy as np
import numpy.typing as npt

type BoolArray = npt.NDArray[np.bool_]
type FloatArray = npt.NDArray[np.float64]
type IntArray = npt.NDArray[np.int64]


@dataclass(frozen=True)
class StageScores:
    """Hold finite first-, second-, and third-stage PL scores (ADR-056).

    Stage ``k`` of the top-three PL model takes the softmax of the remaining
    horses' stage-``k`` scores. Each field is a one-dimensional float64 array in
    the original row order, and all three have the same length.

    Raises:
        ValueError: If a field is not a one-dimensional real numeric array
            (bool and complex dtypes are rejected), is not finite, or the
            lengths differ.
    """

    first: FloatArray
    second: FloatArray
    third: FloatArray

    def __post_init__(self) -> None:
        """Validate and normalize the score arrays."""
        first = _stage_score_values(self.first, "first")
        second = _stage_score_values(self.second, "second")
        third = _stage_score_values(self.third, "third")
        if len(first) != len(second) or len(first) != len(third):
            raise ValueError("stage score arrays must have the same length")
        object.__setattr__(self, "first", first)
        object.__setattr__(self, "second", second)
        object.__setattr__(self, "third", third)

    @classmethod
    def from_stage_offsets(
        cls,
        shared: npt.ArrayLike,
        first_offset: npt.ArrayLike,
        third_offset: npt.ArrayLike,
    ) -> StageScores:
        """Build stage scores from a shared score and first- and third-stage offsets.

        The stage scores are ``(shared + first_offset, shared, shared + third_offset)``.
        When ``third_offset`` is all zero, the third stage reuses ``shared`` and
        is bit-identical to it.

        Raises:
            ValueError: If an input is not a finite one-dimensional real numeric
                array or the lengths differ.
        """
        shared_values = _stage_score_values(shared, "shared")
        first_offset_values = _stage_score_values(first_offset, "first_offset")
        third_offset_values = _stage_score_values(third_offset, "third_offset")
        if len(shared_values) != len(first_offset_values) or len(shared_values) != len(
            third_offset_values
        ):
            raise ValueError("stage offsets must have the same length as shared")
        third = (
            shared_values
            if np.all(third_offset_values == 0.0)
            else shared_values + third_offset_values
        )
        return cls(shared_values + first_offset_values, shared_values, third)


@dataclass(frozen=True)
class StageTemperatures:
    """Hold positive finite temperatures for the first three PL stages."""

    first: float
    second: float
    third: float

    def __post_init__(self) -> None:
        """Validate the temperature for every finishing stage."""
        object.__setattr__(self, "first", _stage_temperature_value(self.first))
        object.__setattr__(self, "second", _stage_temperature_value(self.second))
        object.__setattr__(self, "third", _stage_temperature_value(self.third))

    def values(self) -> tuple[float, float, float]:
        """Return temperatures in first-through-third stage order."""
        return self.first, self.second, self.third


@dataclass(frozen=True)
class RaceLayout:
    """Describe contiguous races as a padded row matrix.

    ``row_indices`` maps valid padded cells to the original row order. Padding
    cells contain ``-1`` and are false in ``mask``.
    """

    group_sizes: tuple[int, ...]
    offsets: IntArray = field(init=False, repr=False)
    row_indices: IntArray = field(init=False, repr=False)
    mask: BoolArray = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """Validate group sizes and build the padded race layout."""
        if not self.group_sizes:
            raise ValueError("group_sizes must contain at least one race")
        if any(
            isinstance(group_size, bool) or not isinstance(group_size, int)
            for group_size in self.group_sizes
        ):
            raise ValueError("group sizes must be integers")
        if any(group_size < 3 for group_size in self.group_sizes):
            raise ValueError("group sizes must be at least 3")

        normalized_sizes = tuple(self.group_sizes)
        offsets = np.empty(len(normalized_sizes) + 1, dtype=np.int64)
        offsets[0] = 0
        offsets[1:] = np.cumsum(np.asarray(normalized_sizes, dtype=np.int64))
        row_indices = np.full((len(normalized_sizes), max(normalized_sizes)), -1, dtype=np.int64)
        for race_index, (start, stop) in enumerate(pairwise(offsets)):
            row_indices[race_index, : stop - start] = np.arange(start, stop, dtype=np.int64)

        object.__setattr__(self, "group_sizes", normalized_sizes)
        object.__setattr__(self, "offsets", offsets)
        object.__setattr__(self, "row_indices", row_indices)
        object.__setattr__(self, "mask", row_indices >= 0)

    @classmethod
    def from_group_sizes(cls, group_sizes: Sequence[int]) -> RaceLayout:
        """Build a layout from contiguous race group sizes."""
        return cls(tuple(group_sizes))

    @property
    def race_count(self) -> int:
        """Return the number of races."""
        return len(self.group_sizes)

    @property
    def row_count(self) -> int:
        """Return the number of unpadded rows."""
        return int(self.offsets[-1])


@dataclass(frozen=True)
class Top3PlackettLuce:
    """Hold top-three NLL values and derivatives in original row order."""

    total_nll: float
    race_nll: FloatArray
    stage_nll: FloatArray
    gradient: FloatArray
    hessian_diagonal: FloatArray


@dataclass(frozen=True)
class MarginalProbabilities:
    """Hold each horse's probability of winning, top-two, and top-three finishes."""

    win: FloatArray
    top2: FloatArray
    top3: FloatArray


@dataclass(frozen=True)
class CombinationLogProbabilities:
    """Hold race-level log probabilities for the actual top-three combinations."""

    win: FloatArray
    exacta: FloatArray
    quinella: FloatArray
    trifecta: FloatArray
    trio: FloatArray


@dataclass(frozen=True)
class OrderProbabilities:
    """Hold all top-three PL order and unordered-combination probabilities."""

    exacta: FloatArray
    trifecta: FloatArray
    quinella: FloatArray
    wide: FloatArray
    trio: FloatArray


def top3_order_probabilities(
    scores: npt.ArrayLike,
    *,
    temperature: float = 1.0,
) -> OrderProbabilities:
    """Return all ordered and unordered top-three PL probabilities for one race.

    Array indices follow the input score order. Entries that repeat a horse
    have probability zero. At least three scores are required.
    """
    scaled_scores = _scaled_single_race_scores(scores, temperature)
    field_size = len(scaled_scores)
    log_exacta = np.full((field_size, field_size), -np.inf, dtype=np.float64)
    log_trifecta = np.full((field_size, field_size, field_size), -np.inf, dtype=np.float64)
    log_total = _logsumexp(scaled_scores)

    for first in range(field_size):
        after_first = np.arange(field_size) != first
        log_first = scaled_scores[first] - log_total
        log_after_first = _logsumexp(scaled_scores[after_first])
        for second in np.flatnonzero(after_first):
            after_second = after_first.copy()
            after_second[second] = False
            log_exacta[first, second] = log_first + scaled_scores[second] - log_after_first
            log_after_second = _logsumexp(scaled_scores[after_second])
            for third in np.flatnonzero(after_second):
                log_trifecta[first, second, third] = (
                    log_exacta[first, second] + scaled_scores[third] - log_after_second
                )

    log_quinella = np.full_like(log_exacta, -np.inf)
    log_wide = np.full_like(log_exacta, -np.inf)
    log_trio = np.full_like(log_trifecta, -np.inf)
    for first_horse, second_horse in combinations(range(field_size), 2):
        quinella = np.logaddexp(
            log_exacta[first_horse, second_horse], log_exacta[second_horse, first_horse]
        )
        log_quinella[first_horse, second_horse] = quinella
        log_quinella[second_horse, first_horse] = quinella

        wide_logs: list[np.float64] = []
        for third_horse in range(field_size):
            if third_horse in (first_horse, second_horse):
                continue
            wide_logs.extend(
                [
                    log_trifecta[first_horse, second_horse, third_horse],
                    log_trifecta[first_horse, third_horse, second_horse],
                    log_trifecta[second_horse, first_horse, third_horse],
                    log_trifecta[second_horse, third_horse, first_horse],
                    log_trifecta[third_horse, first_horse, second_horse],
                    log_trifecta[third_horse, second_horse, first_horse],
                ]
            )
        wide = np.logaddexp.reduce(np.asarray(wide_logs, dtype=np.float64))
        log_wide[first_horse, second_horse] = wide
        log_wide[second_horse, first_horse] = wide

    for horses in combinations(range(field_size), 3):
        first_horse, second_horse, third_horse = horses
        trio = np.logaddexp.reduce(
            np.asarray(
                [
                    log_trifecta[first_horse, second_horse, third_horse],
                    log_trifecta[first_horse, third_horse, second_horse],
                    log_trifecta[second_horse, first_horse, third_horse],
                    log_trifecta[second_horse, third_horse, first_horse],
                    log_trifecta[third_horse, first_horse, second_horse],
                    log_trifecta[third_horse, second_horse, first_horse],
                ],
                dtype=np.float64,
            )
        )
        log_trio[first_horse, second_horse, third_horse] = trio
        log_trio[first_horse, third_horse, second_horse] = trio
        log_trio[second_horse, first_horse, third_horse] = trio
        log_trio[second_horse, third_horse, first_horse] = trio
        log_trio[third_horse, first_horse, second_horse] = trio
        log_trio[third_horse, second_horse, first_horse] = trio

    return OrderProbabilities(
        exacta=np.exp(log_exacta),
        trifecta=np.exp(log_trifecta),
        quinella=np.exp(log_quinella),
        wide=np.exp(log_wide),
        trio=np.exp(log_trio),
    )


def top3_plackett_luce(
    scores: npt.ArrayLike | StageScores,
    finish_positions: npt.ArrayLike,
    layout: RaceLayout,
    *,
    temperature: float | StageTemperatures = 1.0,
) -> Top3PlackettLuce:
    """Return top-three PL NLL values and score derivatives.

    The returned gradient and Hessian diagonal differentiate the total NLL
    with respect to the supplied, unscaled scores. They are one-dimensional
    for one-dimensional scores and have shape ``(n, 3)`` for ``StageScores``,
    where column ``k`` differentiates with respect to the stage-``k`` scores.

    With ``StageScores``, stage ``k`` divides its own scores by its temperature:
    a float ``temperature`` applies to every stage, and ``StageTemperatures``
    gives one value per stage. The score rows must match the layout rows.
    """
    if isinstance(scores, StageScores):
        stage_temperature = _as_stage_temperatures(temperature)
        positions = padded_finish_positions(finish_positions, layout)
        ordered_slots = np.argsort(positions, axis=1)[:, :3]
        stage_padded_scores = _padded_stage_scores(scores, layout, stage_temperature)
        probabilities, stage_nll = _stage_probabilities(
            stage_padded_scores, ordered_slots, layout.mask
        )
        stage_temperatures = np.asarray(stage_temperature.values(), dtype=np.float64)
        padded_gradient = probabilities / stage_temperatures[:, np.newaxis, np.newaxis]
        race_indices = np.arange(layout.race_count)
        for stage_index in range(3):
            padded_gradient[stage_index, race_indices, ordered_slots[:, stage_index]] -= (
                1.0 / stage_temperatures[stage_index]
            )
        padded_hessian = (
            probabilities
            * (1.0 - probabilities)
            / (stage_temperatures[:, np.newaxis, np.newaxis] ** 2)
        )
        gradient = np.empty((layout.row_count, 3), dtype=np.float64)
        hessian_diagonal = np.empty((layout.row_count, 3), dtype=np.float64)
        for stage_index in range(3):
            gradient[:, stage_index] = _rows_from_padded(padded_gradient[stage_index], layout)
            hessian_diagonal[:, stage_index] = _rows_from_padded(
                padded_hessian[stage_index], layout
            )
        return Top3PlackettLuce(
            total_nll=float(stage_nll.sum()),
            race_nll=stage_nll.sum(axis=1),
            stage_nll=stage_nll,
            gradient=gradient,
            hessian_diagonal=hessian_diagonal,
        )

    if isinstance(temperature, StageTemperatures):
        positions = padded_finish_positions(finish_positions, layout)
        ordered_slots = np.argsort(positions, axis=1)[:, :3]
        stage_padded_scores = _padded_stage_scores(scores, layout, temperature)
        probabilities, stage_nll = _stage_probabilities(
            stage_padded_scores, ordered_slots, layout.mask
        )
        stage_temperatures = np.asarray(temperature.values(), dtype=np.float64)
        padded_gradient = (probabilities / stage_temperatures[:, np.newaxis, np.newaxis]).sum(
            axis=0
        )
        race_indices = np.arange(layout.race_count)
        for stage_index in range(3):
            padded_gradient[race_indices, ordered_slots[:, stage_index]] -= (
                1.0 / stage_temperatures[stage_index]
            )
        padded_hessian = (
            probabilities
            * (1.0 - probabilities)
            / (stage_temperatures[:, np.newaxis, np.newaxis] ** 2)
        ).sum(axis=0)
        return Top3PlackettLuce(
            total_nll=float(stage_nll.sum()),
            race_nll=stage_nll.sum(axis=1),
            stage_nll=stage_nll,
            gradient=_rows_from_padded(padded_gradient, layout),
            hessian_diagonal=_rows_from_padded(padded_hessian, layout),
        )

    scaled_scores, temperature_value = _scaled_scores(scores, layout, temperature)
    positions = padded_finish_positions(finish_positions, layout)
    ordered_slots = np.argsort(positions, axis=1)[:, :3]
    padded_scores = _pad_scores(scaled_scores, layout)
    probabilities, stage_nll = _stage_probabilities(padded_scores, ordered_slots, layout.mask)

    padded_gradient = probabilities.sum(axis=0)
    race_indices = np.arange(layout.race_count)
    for stage_index in range(3):
        padded_gradient[race_indices, ordered_slots[:, stage_index]] -= 1.0
    padded_hessian = (probabilities * (1.0 - probabilities)).sum(axis=0)

    return Top3PlackettLuce(
        total_nll=float(stage_nll.sum()),
        race_nll=stage_nll.sum(axis=1),
        stage_nll=stage_nll,
        gradient=_rows_from_padded(padded_gradient, layout) / temperature_value,
        hessian_diagonal=_rows_from_padded(padded_hessian, layout)
        / (temperature_value * temperature_value),
    )


def stage_offset_derivatives(
    shared: npt.ArrayLike,
    first_offset: npt.ArrayLike,
    third_offset: npt.ArrayLike,
    finish_positions: npt.ArrayLike,
    layout: RaceLayout,
) -> tuple[FloatArray, FloatArray]:
    """Return total-NLL derivatives for shared and first- and third-stage offsets.

    The stage scores are ``(shared + first_offset, shared, shared + third_offset)``
    at temperature 1. Each stage's NLL depends only on its own stage scores, so
    the shared-score derivatives are the sums over the three stages.

    Returns:
        The gradient and the exact Hessian diagonal of the total top-three NLL,
        each with shape ``(n, 3)`` in the original row order. Columns 0, 1 and 2
        are the derivatives with respect to ``shared``, ``first_offset`` and
        ``third_offset``.

    Raises:
        ValueError: If the inputs are not finite one-dimensional arrays of the
            layout's row count or the finishing positions are invalid.
    """
    result = top3_plackett_luce(
        StageScores.from_stage_offsets(shared, first_offset, third_offset),
        finish_positions,
        layout,
    )
    return (
        np.column_stack(
            (
                result.gradient.sum(axis=1),
                result.gradient[:, 0],
                result.gradient[:, 2],
            )
        ),
        np.column_stack(
            (
                result.hessian_diagonal.sum(axis=1),
                result.hessian_diagonal[:, 0],
                result.hessian_diagonal[:, 2],
            )
        ),
    )


def top3_marginal_probabilities(
    scores: npt.ArrayLike | StageScores,
    layout: RaceLayout,
    *,
    temperature: float | StageTemperatures = 1.0,
    chunk_races: int = 256,
) -> MarginalProbabilities:
    """Return PL win, top-two, and top-three marginal probabilities.

    Races are calculated in chunks so the temporary conditional-probability
    matrix is bounded by ``chunk_races * max_group_size ** 2``.

    With ``StageScores``, the winner uses the stage-1 softmax, second place the
    stage-2 softmax without the winner, and third place the stage-3 softmax
    without the first two; each stage divides its own scores by its temperature
    (a float ``temperature`` applies to every stage).
    """
    if isinstance(scores, StageScores):
        if isinstance(chunk_races, bool) or not isinstance(chunk_races, int) or chunk_races < 1:
            raise ValueError("chunk_races must be a positive integer")
        stage_padded_scores = _padded_stage_scores(
            scores, layout, _as_stage_temperatures(temperature)
        )
        padded_win = np.zeros_like(stage_padded_scores[0])
        padded_top2 = np.zeros_like(stage_padded_scores[0])
        padded_top3 = np.zeros_like(stage_padded_scores[0])
        for start in range(0, layout.race_count, chunk_races):
            stop = min(start + chunk_races, layout.race_count)
            win, top2, top3 = _chunk_marginal_probabilities(
                (
                    stage_padded_scores[0][start:stop],
                    stage_padded_scores[1][start:stop],
                    stage_padded_scores[2][start:stop],
                ),
                layout.mask[start:stop],
            )
            padded_win[start:stop] = win
            padded_top2[start:stop] = top2
            padded_top3[start:stop] = top3
        return MarginalProbabilities(
            win=_rows_from_padded(padded_win, layout),
            top2=_rows_from_padded(padded_top2, layout),
            top3=_rows_from_padded(padded_top3, layout),
        )

    if isinstance(temperature, StageTemperatures):
        if isinstance(chunk_races, bool) or not isinstance(chunk_races, int) or chunk_races < 1:
            raise ValueError("chunk_races must be a positive integer")
        stage_padded_scores = _padded_stage_scores(scores, layout, temperature)
        padded_win = np.zeros_like(stage_padded_scores[0])
        padded_top2 = np.zeros_like(stage_padded_scores[0])
        padded_top3 = np.zeros_like(stage_padded_scores[0])
        for start in range(0, layout.race_count, chunk_races):
            stop = min(start + chunk_races, layout.race_count)
            win, top2, top3 = _chunk_marginal_probabilities(
                (
                    stage_padded_scores[0][start:stop],
                    stage_padded_scores[1][start:stop],
                    stage_padded_scores[2][start:stop],
                ),
                layout.mask[start:stop],
            )
            padded_win[start:stop] = win
            padded_top2[start:stop] = top2
            padded_top3[start:stop] = top3
        return MarginalProbabilities(
            win=_rows_from_padded(padded_win, layout),
            top2=_rows_from_padded(padded_top2, layout),
            top3=_rows_from_padded(padded_top3, layout),
        )

    scaled_scores, _ = _scaled_scores(scores, layout, temperature)
    if isinstance(chunk_races, bool) or not isinstance(chunk_races, int) or chunk_races < 1:
        raise ValueError("chunk_races must be a positive integer")
    padded_scores = _pad_scores(scaled_scores, layout)
    padded_win = np.zeros_like(padded_scores)
    padded_top2 = np.zeros_like(padded_scores)
    padded_top3 = np.zeros_like(padded_scores)
    for start in range(0, layout.race_count, chunk_races):
        stop = min(start + chunk_races, layout.race_count)
        win, top2, top3 = _chunk_marginal_probabilities(
            padded_scores[start:stop], layout.mask[start:stop]
        )
        padded_win[start:stop] = win
        padded_top2[start:stop] = top2
        padded_top3[start:stop] = top3

    return MarginalProbabilities(
        win=_rows_from_padded(padded_win, layout),
        top2=_rows_from_padded(padded_top2, layout),
        top3=_rows_from_padded(padded_top3, layout),
    )


def top3_combination_log_probabilities(
    scores: npt.ArrayLike | StageScores,
    finish_positions: npt.ArrayLike,
    layout: RaceLayout,
    *,
    temperature: float | StageTemperatures = 1.0,
) -> CombinationLogProbabilities:
    """Return log probabilities of the actual win and top-three combinations.

    With ``StageScores``, each position of an order uses its own stage scores
    divided by that stage's temperature (a float ``temperature`` applies to
    every stage).
    """
    padded_scores: FloatArray | tuple[FloatArray, FloatArray, FloatArray]
    if isinstance(scores, StageScores):
        positions = padded_finish_positions(finish_positions, layout)
        ordered_slots = np.argsort(positions, axis=1)[:, :3]
        padded_scores = _padded_stage_scores(scores, layout, _as_stage_temperatures(temperature))
    elif isinstance(temperature, StageTemperatures):
        positions = padded_finish_positions(finish_positions, layout)
        ordered_slots = np.argsort(positions, axis=1)[:, :3]
        padded_scores = _padded_stage_scores(scores, layout, temperature)
    else:
        scaled_scores, _ = _scaled_scores(scores, layout, temperature)
        positions = padded_finish_positions(finish_positions, layout)
        ordered_slots = np.argsort(positions, axis=1)[:, :3]
        padded_scores = _pad_scores(scaled_scores, layout)

    winning_order = ordered_slots[:, :1]
    exacta_order = ordered_slots[:, :2]
    trifecta_order = ordered_slots
    reverse_exacta_order = exacta_order[:, ::-1]
    quinella = np.logaddexp(
        _log_order_probability(padded_scores, exacta_order, layout.mask),
        _log_order_probability(padded_scores, reverse_exacta_order, layout.mask),
    )
    trio_orders = np.stack(
        [ordered_slots[:, permutation] for permutation in permutations(range(3))],
        axis=0,
    )
    trio_log_probabilities = np.stack(
        [_log_order_probability(padded_scores, order, layout.mask) for order in trio_orders],
        axis=0,
    )

    return CombinationLogProbabilities(
        win=_log_order_probability(padded_scores, winning_order, layout.mask),
        exacta=_log_order_probability(padded_scores, exacta_order, layout.mask),
        quinella=quinella,
        trifecta=_log_order_probability(padded_scores, trifecta_order, layout.mask),
        trio=np.logaddexp.reduce(trio_log_probabilities, axis=0),
    )


def _scaled_scores(
    scores: npt.ArrayLike,
    layout: RaceLayout,
    temperature: float,
) -> tuple[FloatArray, float]:
    temperature_value = _temperature_value(temperature)
    values = np.asarray(scores, dtype=np.float64)
    if values.ndim != 1 or len(values) != layout.row_count:
        raise ValueError("scores must be a one-dimensional array matching the layout rows")
    if not np.all(np.isfinite(values)):
        raise ValueError("scores must be finite")
    scaled_scores = values / temperature_value
    if not np.all(np.isfinite(scaled_scores)):
        raise ValueError("scores divided by temperature must be finite")
    return scaled_scores, temperature_value


def _stage_scaled_scores(
    scores: npt.ArrayLike,
    layout: RaceLayout,
    temperatures: StageTemperatures,
) -> tuple[FloatArray, FloatArray, FloatArray]:
    values = np.asarray(scores, dtype=np.float64)
    if values.ndim != 1 or len(values) != layout.row_count:
        raise ValueError("scores must be a one-dimensional array matching the layout rows")
    if not np.all(np.isfinite(values)):
        raise ValueError("scores must be finite")
    scaled_scores = (
        values / temperatures.first,
        values / temperatures.second,
        values / temperatures.third,
    )
    if not all(np.all(np.isfinite(values)) for values in scaled_scores):
        raise ValueError("scores divided by temperature must be finite")
    return scaled_scores


def _padded_stage_scores(
    scores: npt.ArrayLike | StageScores,
    layout: RaceLayout,
    temperatures: StageTemperatures,
) -> tuple[FloatArray, FloatArray, FloatArray]:
    if isinstance(scores, StageScores):
        return _padded_stage_score_values(scores, layout, temperatures)
    first, second, third = _stage_scaled_scores(scores, layout, temperatures)
    return (
        _pad_scores(first, layout),
        _pad_scores(second, layout),
        _pad_scores(third, layout),
    )


def _padded_stage_score_values(
    scores: StageScores,
    layout: RaceLayout,
    temperatures: StageTemperatures,
) -> tuple[FloatArray, FloatArray, FloatArray]:
    if (
        len(scores.first) != layout.row_count
        or len(scores.second) != layout.row_count
        or len(scores.third) != layout.row_count
    ):
        raise ValueError("stage scores must be one-dimensional arrays matching the layout rows")
    scaled_scores = (
        scores.first / temperatures.first,
        scores.second / temperatures.second,
        scores.third / temperatures.third,
    )
    if not all(np.all(np.isfinite(values)) for values in scaled_scores):
        raise ValueError("scores divided by temperature must be finite")
    return (
        _pad_scores(scaled_scores[0], layout),
        _pad_scores(scaled_scores[1], layout),
        _pad_scores(scaled_scores[2], layout),
    )


def _scaled_single_race_scores(scores: npt.ArrayLike, temperature: float) -> FloatArray:
    temperature_value = _temperature_value(temperature)
    values = np.asarray(scores, dtype=np.float64)
    if values.ndim != 1:
        raise ValueError("scores must be a one-dimensional array")
    if len(values) < 3:
        raise ValueError("scores must contain at least 3 horses")
    if not np.all(np.isfinite(values)):
        raise ValueError("scores must be finite")
    scaled_scores = values / temperature_value
    if not np.all(np.isfinite(scaled_scores)):
        raise ValueError("scores divided by temperature must be finite")
    return scaled_scores


def _temperature_value(temperature: float) -> float:
    if isinstance(temperature, bool):
        raise ValueError("temperature must be a positive finite number")
    try:
        value = float(temperature)
    except (TypeError, ValueError) as exc:
        raise ValueError("temperature must be a positive finite number") from exc
    if not np.isfinite(value) or value <= 0.0:
        raise ValueError("temperature must be a positive finite number")
    return value


def _stage_temperature_value(temperature: object) -> float:
    if isinstance(temperature, bool) or not isinstance(temperature, Real):
        raise ValueError("stage temperatures must be positive finite numbers")
    value = float(temperature)
    if not np.isfinite(value) or value <= 0.0:
        raise ValueError("stage temperatures must be positive finite numbers")
    return value


def _as_stage_temperatures(temperature: float | StageTemperatures) -> StageTemperatures:
    if isinstance(temperature, StageTemperatures):
        return temperature
    value = _temperature_value(temperature)
    return StageTemperatures(value, value, value)


def _stage_score_values(values: npt.ArrayLike, name: str) -> FloatArray:
    try:
        raw_values = np.asarray(values)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a one-dimensional numeric array") from exc
    if (
        raw_values.ndim != 1
        or np.issubdtype(raw_values.dtype, np.bool_)
        or not np.issubdtype(raw_values.dtype, np.number)
        or np.issubdtype(raw_values.dtype, np.complexfloating)
    ):
        raise ValueError(f"{name} must be a one-dimensional numeric array")
    result = raw_values.astype(np.float64, copy=False)
    if not np.all(np.isfinite(result)):
        raise ValueError(f"{name} must be finite")
    return result


def padded_finish_positions(finish_positions: npt.ArrayLike, layout: RaceLayout) -> IntArray:
    """Validate 1..n finishing positions per race and return them in the padded layout."""
    values = np.asarray(finish_positions)
    if values.ndim != 1 or len(values) != layout.row_count:
        raise ValueError(
            "finish_positions must be a one-dimensional array matching the layout rows"
        )
    if np.issubdtype(values.dtype, np.bool_) or not np.issubdtype(values.dtype, np.integer):
        raise ValueError("finish_positions must contain integers")

    padded_positions = np.full(layout.mask.shape, layout.mask.shape[1] + 1, dtype=np.int64)
    padded_positions[layout.mask] = values.astype(np.int64, copy=False)
    expected_positions = np.where(
        layout.mask,
        np.arange(1, layout.mask.shape[1] + 1, dtype=np.int64),
        layout.mask.shape[1] + 1,
    )
    if not np.array_equal(np.sort(padded_positions, axis=1), expected_positions):
        raise ValueError("finish_positions must be a 1..n permutation within every race")
    return padded_positions


def _pad_scores(scores: FloatArray, layout: RaceLayout) -> FloatArray:
    padded_scores = np.full(layout.mask.shape, -np.inf, dtype=np.float64)
    padded_scores[layout.mask] = scores
    return padded_scores


def _rows_from_padded(values: FloatArray, layout: RaceLayout) -> FloatArray:
    rows = np.empty(layout.row_count, dtype=np.float64)
    rows[layout.row_indices[layout.mask]] = values[layout.mask]
    return rows


def _stage_probabilities(
    padded_scores: FloatArray | tuple[FloatArray, FloatArray, FloatArray],
    ordered_slots: IntArray,
    mask: BoolArray,
) -> tuple[FloatArray, FloatArray]:
    if isinstance(padded_scores, tuple):
        return _stage_temperature_probabilities(padded_scores, ordered_slots, mask)

    active = mask.copy()
    race_indices = np.arange(padded_scores.shape[0])
    probabilities = np.empty((3, *padded_scores.shape), dtype=np.float64)
    stage_nll = np.empty((padded_scores.shape[0], 3), dtype=np.float64)
    for stage_index in range(3):
        stage_scores = np.where(active, padded_scores, -np.inf)
        maxima = stage_scores.max(axis=1)
        weights = np.exp(stage_scores - maxima[:, np.newaxis])
        normalizers = weights.sum(axis=1)
        probabilities[stage_index] = weights / normalizers[:, np.newaxis]
        selected_slots = ordered_slots[:, stage_index]
        stage_nll[:, stage_index] = (
            maxima + np.log(normalizers) - stage_scores[race_indices, selected_slots]
        )
        active[race_indices, selected_slots] = False
    return probabilities, stage_nll


def _stage_temperature_probabilities(
    padded_scores: tuple[FloatArray, FloatArray, FloatArray],
    ordered_slots: IntArray,
    mask: BoolArray,
) -> tuple[FloatArray, FloatArray]:
    active = mask.copy()
    race_indices = np.arange(padded_scores[0].shape[0])
    probabilities = np.empty((3, *padded_scores[0].shape), dtype=np.float64)
    stage_nll = np.empty((padded_scores[0].shape[0], 3), dtype=np.float64)
    for stage_index, stage_source in enumerate(padded_scores):
        stage_scores = np.where(active, stage_source, -np.inf)
        maxima = stage_scores.max(axis=1)
        weights = np.exp(stage_scores - maxima[:, np.newaxis])
        normalizers = weights.sum(axis=1)
        probabilities[stage_index] = weights / normalizers[:, np.newaxis]
        selected_slots = ordered_slots[:, stage_index]
        stage_nll[:, stage_index] = (
            maxima + np.log(normalizers) - stage_scores[race_indices, selected_slots]
        )
        active[race_indices, selected_slots] = False
    return probabilities, stage_nll


def _chunk_marginal_probabilities(
    padded_scores: FloatArray | tuple[FloatArray, FloatArray, FloatArray],
    mask: BoolArray,
) -> tuple[FloatArray, FloatArray, FloatArray]:
    if isinstance(padded_scores, tuple):
        return _stage_chunk_marginal_probabilities(padded_scores, mask)

    win = _softmax(padded_scores, axis=1)
    second_total = np.zeros_like(padded_scores)
    third_total = np.zeros_like(padded_scores)
    chunk_size, max_group_size = padded_scores.shape

    for first_slot in range(max_group_size):
        after_first = padded_scores.copy()
        after_first[:, first_slot] = -np.inf
        second = _softmax(after_first, axis=1)
        second_path = win[:, first_slot, np.newaxis] * second
        second_total += second_path

        after_second = np.broadcast_to(
            after_first[:, np.newaxis, :], (chunk_size, max_group_size, max_group_size)
        ).copy()
        after_second[:, np.arange(max_group_size), np.arange(max_group_size)] = -np.inf
        third = _softmax(after_second, axis=2)
        third_total += (second_path[:, :, np.newaxis] * third).sum(axis=1)

    top2 = win + second_total
    top3 = top2 + third_total
    return win * mask, top2 * mask, top3 * mask


def _stage_chunk_marginal_probabilities(
    padded_scores: tuple[FloatArray, FloatArray, FloatArray],
    mask: BoolArray,
) -> tuple[FloatArray, FloatArray, FloatArray]:
    first_scores, second_scores, third_scores = padded_scores
    win = _softmax(first_scores, axis=1)
    second_total = np.zeros_like(first_scores)
    third_total = np.zeros_like(first_scores)
    chunk_size, max_group_size = first_scores.shape

    for first_slot in range(max_group_size):
        after_first = second_scores.copy()
        after_first[:, first_slot] = -np.inf
        second = _softmax(after_first, axis=1)
        second_path = win[:, first_slot, np.newaxis] * second
        second_total += second_path

        after_second = np.broadcast_to(
            third_scores[:, np.newaxis, :], (chunk_size, max_group_size, max_group_size)
        ).copy()
        after_second[:, :, first_slot] = -np.inf
        after_second[:, np.arange(max_group_size), np.arange(max_group_size)] = -np.inf
        third = _softmax(after_second, axis=2)
        third_total += (second_path[:, :, np.newaxis] * third).sum(axis=1)

    top2 = win + second_total
    top3 = top2 + third_total
    return win * mask, top2 * mask, top3 * mask


def _softmax(values: FloatArray, *, axis: int) -> FloatArray:
    maxima = values.max(axis=axis, keepdims=True)
    weights = np.exp(values - maxima)
    return weights / weights.sum(axis=axis, keepdims=True)


def _logsumexp(values: FloatArray) -> float:
    maximum = float(values.max())
    return maximum + float(np.log(np.exp(values - maximum).sum()))


def _log_order_probability(
    padded_scores: FloatArray | tuple[FloatArray, FloatArray, FloatArray],
    ordered_slots: IntArray,
    mask: BoolArray,
) -> FloatArray:
    if isinstance(padded_scores, tuple):
        return _stage_log_order_probability(padded_scores, ordered_slots, mask)

    active = mask.copy()
    race_indices = np.arange(padded_scores.shape[0])
    log_probability = np.zeros(padded_scores.shape[0], dtype=np.float64)
    for stage_index in range(ordered_slots.shape[1]):
        stage_scores = np.where(active, padded_scores, -np.inf)
        maxima = stage_scores.max(axis=1)
        normalizers = np.exp(stage_scores - maxima[:, np.newaxis]).sum(axis=1)
        selected_slots = ordered_slots[:, stage_index]
        log_probability += stage_scores[race_indices, selected_slots] - maxima - np.log(normalizers)
        active[race_indices, selected_slots] = False
    return log_probability


def _stage_log_order_probability(
    padded_scores: tuple[FloatArray, FloatArray, FloatArray],
    ordered_slots: IntArray,
    mask: BoolArray,
) -> FloatArray:
    active = mask.copy()
    race_indices = np.arange(padded_scores[0].shape[0])
    log_probability = np.zeros(padded_scores[0].shape[0], dtype=np.float64)
    for stage_index, stage_source in enumerate(padded_scores[: ordered_slots.shape[1]]):
        stage_scores = np.where(active, stage_source, -np.inf)
        maxima = stage_scores.max(axis=1)
        normalizers = np.exp(stage_scores - maxima[:, np.newaxis]).sum(axis=1)
        selected_slots = ordered_slots[:, stage_index]
        log_probability += stage_scores[race_indices, selected_slots] - maxima - np.log(normalizers)
        active[race_indices, selected_slots] = False
    return log_probability


__all__ = [
    "CombinationLogProbabilities",
    "MarginalProbabilities",
    "OrderProbabilities",
    "RaceLayout",
    "StageScores",
    "StageTemperatures",
    "Top3PlackettLuce",
    "padded_finish_positions",
    "stage_offset_derivatives",
    "top3_combination_log_probabilities",
    "top3_marginal_probabilities",
    "top3_order_probabilities",
    "top3_plackett_luce",
]
