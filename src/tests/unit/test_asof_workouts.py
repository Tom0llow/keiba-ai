"""Tests for the workout summaries."""

import numpy as np
import pytest

from make_features.asof_history.source import WorkoutTable
from make_features.asof_history.workouts import summarize_workouts


def _sessions(rows: list[tuple[int, int, float, float]]) -> WorkoutTable:
    horse, day, total, last = (np.array(values) for values in zip(*rows, strict=True))
    return WorkoutTable(
        horse=horse,
        day=day,
        centre=np.zeros(len(rows), dtype=np.int64),
        total=total.astype(np.float64),
        last=last.astype(np.float64),
    )


def test_sessions_end_the_day_before_the_race() -> None:
    sessions = _sessions([(0, 91, 50, 12), (0, 92, 50, 12), (0, 99, 50, 12), (0, 100, 50, 12)])
    result = summarize_workouts("hc", sessions, np.array([0]), np.array([100]))

    assert result["hc_w1_n"][0] == 2  # days 92 and 99
    assert result["hc_w4_n"][0] == 3


def test_times_are_compared_with_every_horse_of_the_centre_and_day() -> None:
    sessions = _sessions([(0, 95, 50, 12.0), (-1, 95, 52, 12.5), (-1, 95, 56, 13.0)])
    result = summarize_workouts("wc", sessions, np.array([0]), np.array([100]))

    assert result["wc_w1_t"][0] == pytest.approx(-2)
    assert result["wc_w1_l"][0] == pytest.approx(-0.5)
    assert result["wc_w1_n"][0] == 1


def test_best_covers_fifteen_days_and_differs_from_the_year_mean() -> None:
    rows = [(0, 60, 40, 11.0), (0, 85, 48, 12.0), (0, 95, 50, 12.0)]
    others = [(-1, day, 50.0, 12.0) for _, day, _, _ in rows for _ in range(2)]
    result = summarize_workouts("hc", _sessions([*rows, *others]), np.array([0]), np.array([100]))

    assert result["hc_b14_t"][0] == pytest.approx(-2)
    assert result["hc_yr_t"][0] == pytest.approx(-4)
    assert result["hc_dyr_t"][0] == pytest.approx(2)


def test_a_horse_without_sessions_has_zero_counts_and_missing_times() -> None:
    sessions = _sessions([(1, 95, 50, 12.0)])
    result = summarize_workouts("hc", sessions, np.array([0]), np.array([100]))

    assert result["hc_yr_n"][0] == 0
    assert all(np.isnan(values[0]) for name, values in result.items() if not name.endswith("_n"))
