"""Tests for the result boundary, past starts and grouped aggregation."""

from datetime import date, datetime, timedelta

import numpy as np
import pytest

from make_features.asof_history.contract import RESULT_DELAY_DAYS
from make_features.asof_history.history import (
    PastStarts,
    combine_codes,
    group_mean,
    group_median,
    group_sum,
    last_usable_day,
)
from make_features.asof_history.source import epoch_day
from make_features.real_market import JST
from make_features.reference_raw import result_boundary


def _starts(days: list[int], keys: list[int] | None = None, **values: object) -> PastStarts:
    key = np.array(keys if keys is not None else [0] * len(days))
    return PastStarts(
        key=key,
        lookup=np.asarray(values.get("lookup", key)),
        day=np.array(days),
        is_start=np.asarray(values.get("is_start", [True] * len(days))),
    )


def test_boundary_equals_the_reference_result_boundary() -> None:
    target = date(2020, 3, 14)
    midnight = datetime(2020, 3, 14, tzinfo=JST)
    last = int(last_usable_day(np.array([epoch_day(target)]))[0])
    for age in range(12):
        raced = target - timedelta(days=age)
        started = datetime(raced.year, raced.month, raced.day, 15, tzinfo=JST)
        usable = result_boundary(started, RESULT_DELAY_DAYS) <= midnight
        assert (epoch_day(raced) <= last) is usable, age


def test_lag_skips_starts_newer_than_eight_days() -> None:
    past = _starts([100, 107, 108, 115])
    values = np.array([1.0, 2.0, 3.0, 4.0])

    np.testing.assert_array_equal(past.count, [0, 0, 1, 2])
    np.testing.assert_array_equal(past.lag(values, 1), [np.nan, np.nan, 1.0, 2.0])
    np.testing.assert_array_equal(past.lag(values, 2), [np.nan, np.nan, np.nan, 1.0])
    np.testing.assert_array_equal(past.lag_code(np.array([5, 6, 7, 8]), 1), [-1, -1, 5, 6])


def test_rows_that_are_not_starts_are_never_seen_but_still_look_back() -> None:
    past = _starts([100, 110, 130], is_start=[True, False, False])

    np.testing.assert_array_equal(past.count, [0, 1, 1])
    np.testing.assert_array_equal(past.lag(np.array([1.0, 2.0, 3.0]), 1), [np.nan, 1.0, 1.0])


def test_window_includes_both_ends_and_shrinks_towards_zero() -> None:
    past = _starts([70, 71, 92, 93, 100])
    mean, count = past.window_mean(np.array([8.0, 1.0, 2.0, 16.0, 32.0]), days=29, prior=1.0)

    assert count[-1] == 2  # days 71 and 92, but neither 70 nor 93
    assert mean[-1] == pytest.approx((1.0 + 2.0) / (2 + 1.0))
    assert count[0] == 0
    assert mean[0] == 0.0


def test_window_ignores_missing_values_and_unknown_keys() -> None:
    past = _starts([70, 71, 100, 100], keys=[0, 0, 0, 3])
    mean, count = past.window_mean(np.array([np.nan, 4.0, 1.0, 1.0]), days=50, prior=1.0)

    np.testing.assert_array_equal(count, [0, 0, 1, 0])
    np.testing.assert_allclose(mean, [0, 0, 2.0, 0])


def test_a_row_can_look_up_another_key_than_the_one_it_is_filed_under() -> None:
    past = _starts([70, 71, 100, 130], keys=[1, 2, 2, 1], lookup=np.array([1, 2, 1, 2]))
    mean, _ = past.window_mean(np.array([3.0, 5.0, 7.0, 9.0]), days=100, prior=0.5)

    assert mean[2] == pytest.approx(3.0 / 1.5)  # asks for key 1
    assert mean[3] == pytest.approx((5.0 + 7.0) / 2.5)  # its row 2 is filed under key 2


def test_group_functions_skip_missing_values() -> None:
    values = np.array([1.0, np.nan, 5.0, 2.0, 9.0, np.nan])
    group = np.array([0, 0, 0, 1, 1, 2])

    np.testing.assert_array_equal(group_sum(values, group, 4), [6.0, 11.0, 0.0, 0.0])
    np.testing.assert_array_equal(group_mean(values, group, 4), [3.0, 5.5, np.nan, np.nan])
    np.testing.assert_array_equal(group_median(values, group, 4), [3.0, 5.5, np.nan, np.nan])


def test_combined_codes_are_equal_only_for_equal_tuples() -> None:
    first = np.array([0, 0, 1, 1, 0])
    second = np.array([10**6, 3, 10**6, 3, 10**6])
    codes = combine_codes([first, second, first])

    assert codes[0] == codes[4]
    assert len(set(codes.tolist())) == 4
