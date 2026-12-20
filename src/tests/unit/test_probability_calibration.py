"""Tests for top-three Plackett--Luce temperature calibration."""

from __future__ import annotations

import numpy as np
import pytest

from models.probability.calibration import calibrate_stage_temperatures, calibrate_temperature
from models.probability.plackett_luce import (
    RaceLayout,
    StageScores,
    StageTemperatures,
    top3_plackett_luce,
)


def _sample_positions(
    scores: np.ndarray,
    layout: RaceLayout,
    temperature: float,
    seed: int,
) -> np.ndarray:
    """Draw complete finishing orders from independent PL races."""
    generator = np.random.default_rng(seed)
    positions = np.empty(layout.row_count, dtype=np.int64)
    for start, stop in zip(layout.offsets[:-1], layout.offsets[1:], strict=True):
        remaining = np.arange(start, stop, dtype=np.int64)
        for position in range(1, len(remaining) + 1):
            scaled = scores[remaining] / temperature
            weights = np.exp(scaled - scaled.max())
            winner_offset = generator.choice(len(remaining), p=weights / weights.sum())
            winner = remaining[winner_offset]
            positions[winner] = position
            remaining = np.delete(remaining, winner_offset)
    return positions


def _sample_stage_positions(
    scores: np.ndarray,
    layout: RaceLayout,
    temperatures: StageTemperatures,
    seed: int,
) -> np.ndarray:
    """Draw complete finishing orders with a separate PL temperature for each stage."""
    generator = np.random.default_rng(seed)
    positions = np.empty(layout.row_count, dtype=np.int64)
    for start, stop in zip(layout.offsets[:-1], layout.offsets[1:], strict=True):
        remaining = np.arange(start, stop, dtype=np.int64)
        for position, temperature in enumerate(temperatures.values(), start=1):
            scaled = scores[remaining] / temperature
            weights = np.exp(scaled - scaled.max())
            winner_offset = generator.choice(len(remaining), p=weights / weights.sum())
            winner = remaining[winner_offset]
            positions[winner] = position
            remaining = np.delete(remaining, winner_offset)
        for position in range(4, len(remaining) + 4):
            winner_offset = int(generator.integers(len(remaining)))
            winner = remaining[winner_offset]
            positions[winner] = position
            remaining = np.delete(remaining, winner_offset)
    return positions


def _sample_stage_score_positions(
    scores: StageScores,
    layout: RaceLayout,
    temperatures: StageTemperatures,
    seed: int,
) -> np.ndarray:
    """Draw complete finishing orders from PL stages with separate score arrays."""
    generator = np.random.default_rng(seed)
    positions = np.empty(layout.row_count, dtype=np.int64)
    sources = (scores.first, scores.second, scores.third)
    for start, stop in zip(layout.offsets[:-1], layout.offsets[1:], strict=True):
        remaining = np.arange(start, stop, dtype=np.int64)
        for position, (source, temperature) in enumerate(
            zip(sources, temperatures.values(), strict=True), start=1
        ):
            scaled = source[remaining] / temperature
            weights = np.exp(scaled - scaled.max())
            winner_offset = generator.choice(len(remaining), p=weights / weights.sum())
            winner = remaining[winner_offset]
            positions[winner] = position
            remaining = np.delete(remaining, winner_offset)
        for position in range(4, len(remaining) + 4):
            winner_offset = int(generator.integers(len(remaining)))
            winner = remaining[winner_offset]
            positions[winner] = position
            remaining = np.delete(remaining, winner_offset)
    return positions


def test_calibrate_temperature_recovers_synthetic_pl_temperature_deterministically() -> None:
    generator = np.random.default_rng(20261109)
    layout = RaceLayout((5,) * 1_000)
    scores = generator.normal(size=layout.row_count)
    expected_temperature = 1.7
    positions = _sample_positions(scores, layout, expected_temperature, seed=17)

    result = calibrate_temperature(scores, positions, layout)
    repeated = calibrate_temperature(scores, positions, layout)

    assert result.temperature == pytest.approx(expected_temperature, abs=0.2)
    assert result.calibrated_valid_nll <= result.raw_valid_nll
    assert not result.at_bound
    assert repeated == result


def test_calibrate_temperature_marks_an_out_of_range_optimum_at_the_bound() -> None:
    layout = RaceLayout((4,) * 20)
    scores = np.tile(np.array([3.0, 1.0, 0.0, -2.0]), layout.race_count)
    positions = np.tile(np.array([1, 2, 3, 4], dtype=np.int64), layout.race_count)

    result = calibrate_temperature(scores, positions, layout, temperature_bounds=(0.5, 2.0))

    assert result.at_bound
    assert result.temperature == pytest.approx(0.5, abs=1e-5)


def test_calibrate_temperature_rejects_invalid_search_settings() -> None:
    layout = RaceLayout((3,))
    scores = np.array([0.0, 0.5, -0.5])
    positions = np.array([1, 2, 3], dtype=np.int64)

    with pytest.raises(ValueError, match="strictly increasing"):
        calibrate_temperature(scores, positions, layout, temperature_bounds=(1.0, 1.0))
    with pytest.raises(ValueError, match="positive finite"):
        calibrate_temperature(scores, positions, layout, tolerance=0.0)


def test_calibrate_stage_temperatures_recovers_independent_synthetic_temperatures() -> None:
    generator = np.random.default_rng(20261206)
    layout = RaceLayout((5,) * 2_000)
    scores = generator.normal(size=layout.row_count)
    expected = StageTemperatures(0.7, 1.4, 2.5)
    positions = _sample_stage_positions(scores, layout, expected, seed=17)

    result = calibrate_stage_temperatures(scores, positions, layout)
    repeated = calibrate_stage_temperatures(scores, positions, layout)
    direct = top3_plackett_luce(scores, positions, layout, temperature=result.temperatures)

    assert result.temperatures.first == pytest.approx(expected.first, abs=0.2)
    assert result.temperatures.second == pytest.approx(expected.second, abs=0.25)
    assert result.temperatures.third == pytest.approx(expected.third, abs=0.5)
    assert repeated == result
    for stage_index, calibration in enumerate((result.first, result.second, result.third)):
        assert calibration.calibrated_valid_nll <= calibration.raw_valid_nll
        assert calibration.calibrated_valid_nll == pytest.approx(
            direct.stage_nll[:, stage_index].mean(), rel=1e-12
        )


def test_calibrate_stage_temperatures_uses_the_single_temperature_search_settings() -> None:
    layout = RaceLayout((4,) * 20)
    scores = np.tile(np.array([3.0, 1.0, 0.0, -2.0]), layout.race_count)
    positions = np.tile(np.array([1, 2, 3, 4], dtype=np.int64), layout.race_count)

    result = calibrate_stage_temperatures(scores, positions, layout, temperature_bounds=(0.5, 2.0))

    for calibration in (result.first, result.second, result.third):
        assert calibration.at_bound
        assert calibration.temperature == pytest.approx(0.5, abs=1e-5)
    with pytest.raises(ValueError, match="strictly increasing"):
        calibrate_stage_temperatures(scores, positions, layout, temperature_bounds=(1.0, 1.0))
    with pytest.raises(ValueError, match="positive finite"):
        calibrate_stage_temperatures(scores, positions, layout, tolerance=0.0)


def test_each_stage_temperature_minimizes_its_own_stage_nll_on_a_dense_grid() -> None:
    generator = np.random.default_rng(20261207)
    layout = RaceLayout((6,) * 400)
    scores = generator.normal(size=layout.row_count)
    positions = _sample_stage_positions(scores, layout, StageTemperatures(0.6, 1.0, 1.8), seed=29)
    result = calibrate_stage_temperatures(scores, positions, layout)
    grid = np.exp(np.linspace(np.log(0.05), np.log(20.0), 801))

    for stage_index, calibration in enumerate((result.first, result.second, result.third)):
        other = [1.0, 1.0, 1.0]
        grid_nll = []
        for temperature in grid:
            other[stage_index] = float(temperature)
            stage = top3_plackett_luce(
                scores, positions, layout, temperature=StageTemperatures(*other)
            ).stage_nll[:, stage_index]
            grid_nll.append(float(stage.mean()))
        assert not calibration.at_bound
        assert calibration.calibrated_valid_nll <= min(grid_nll) + 1e-12
        assert calibration.temperature == pytest.approx(
            float(grid[int(np.argmin(grid_nll))]), rel=0.02
        )


def test_calibrate_temperature_recovers_a_shared_temperature_for_stage_scores() -> None:
    generator = np.random.default_rng(20261219)
    layout = RaceLayout((5,) * 1_000)
    scores = StageScores(
        generator.normal(size=layout.row_count),
        generator.normal(size=layout.row_count),
        generator.normal(size=layout.row_count),
    )
    expected_temperature = 1.7
    positions = _sample_stage_score_positions(
        scores,
        layout,
        StageTemperatures(expected_temperature, expected_temperature, expected_temperature),
        seed=17,
    )

    result = calibrate_temperature(scores, positions, layout)
    calibrated = top3_plackett_luce(scores, positions, layout, temperature=result.temperature)

    assert result.temperature == pytest.approx(expected_temperature, abs=0.2)
    assert result.calibrated_valid_nll <= result.raw_valid_nll
    assert result.calibrated_valid_nll == pytest.approx(calibrated.race_nll.mean(), rel=1e-12)


def test_calibrate_stage_temperatures_recovers_stage_scores_temperatures() -> None:
    generator = np.random.default_rng(20261219)
    layout = RaceLayout((5,) * 2_000)
    scores = StageScores(
        generator.normal(size=layout.row_count),
        generator.normal(size=layout.row_count),
        generator.normal(size=layout.row_count),
    )
    expected = StageTemperatures(0.7, 1.4, 2.5)
    positions = _sample_stage_score_positions(scores, layout, expected, seed=29)

    result = calibrate_stage_temperatures(scores, positions, layout)
    calibrated = top3_plackett_luce(scores, positions, layout, temperature=result.temperatures)

    assert result.temperatures.first == pytest.approx(expected.first, abs=0.2)
    assert result.temperatures.second == pytest.approx(expected.second, abs=0.25)
    assert result.temperatures.third == pytest.approx(expected.third, abs=0.5)
    for stage_index, calibration in enumerate((result.first, result.second, result.third)):
        assert calibration.calibrated_valid_nll <= calibration.raw_valid_nll
        assert calibration.calibrated_valid_nll == pytest.approx(
            calibrated.stage_nll[:, stage_index].mean(), rel=1e-12
        )
