"""Tests for the relative columns of one race."""

from dataclasses import replace
from datetime import date

import numpy as np
import pytest

from make_features.asof_history.contract import ASOF_COLUMNS, BASE_COLUMNS
from make_features.asof_history.field import RaceFeatures, calculate_race
from make_features.asof_history.source import epoch_day
from tests.asof_fixtures import quotes, raw_race, win_place_row

DAY = date(2005, 3, 5)
START = epoch_day(DAY) * 1440 + 900
NUMBERS = np.arange(1.0, 7.0)
POSITION = {column.name: index for index, column in enumerate(ASOF_COLUMNS)}


def _calculate(
    base: np.ndarray, prices: list[float | None], numbers: np.ndarray = NUMBERS
) -> RaceFeatures:
    race = raw_race(
        DAY,
        horses=[f"200101000{index}" for index in range(1, 7)],
        finishes=[1, 2, 3, 4, 5, 6],
        odds=[2.0] * 6,
    )
    race = replace(race, o1=(win_place_row(race, 5, prices),))
    result = calculate_race(base, numbers, START, *quotes(race))
    assert isinstance(result, RaceFeatures), result
    return result


def _base(**columns: list[float]) -> np.ndarray:
    base = np.zeros((6, len(BASE_COLUMNS)), dtype=np.float32)
    for name, values in columns.items():
        base[:, POSITION[name]] = values
    return base


def test_relative_values_compare_only_the_priced_runners() -> None:
    base = _base(kal_perf=[1, 2, 3, 4, np.nan, 100], early_rel=[-0.2, -0.1, -0.16, 0, 0, -0.9])
    result = _calculate(base, [2.0, 3.0, 5.0, 9.0, 20.0, None])
    values = result.values

    assert result.runners.tolist() == [True] * 5 + [False]
    assert values.shape == (5, 450)
    assert values.dtype == np.float32
    mean = [-1.5, -0.5, 0.5, 1.5, np.nan]
    np.testing.assert_array_equal(
        values[:, POSITION["kal_perf~"]], np.array(mean, dtype=np.float32)
    )
    np.testing.assert_array_equal(values[:, POSITION["kal_perf^"]], [-3, -2, -1, 0, np.nan])
    assert set(values[:, POSITION["fn_now"]]) == {5}
    assert set(values[:, POSITION["nfront"]]) == {2}
    np.testing.assert_array_equal(values[:, : len(BASE_COLUMNS)], base[:5])


def test_a_column_missing_for_everyone_stays_missing() -> None:
    result = _calculate(_base(kal_perf=[np.nan] * 6), [2.0] * 6)
    assert np.isnan(result.values[:, [POSITION["kal_perf~"], POSITION["kal_perf^"]]]).all()


def test_base_rows_must_be_float32_and_cover_the_card() -> None:
    with pytest.raises(ValueError, match="cover the complete card"):
        _calculate(_base()[:5], [2.0] * 6)
    with pytest.raises(ValueError, match="float32"):
        _calculate(_base().astype(np.float64), [2.0] * 6)
