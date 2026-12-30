"""Tests for the corrected expected value."""

import numpy as np
import pytest

from models.betting.value_correction import ValueCurve, fit_value_curve


def test_a_curve_that_the_returns_follow_exactly_is_recovered() -> None:
    values = np.array([1.05, 1.2, 1.5, 2.0, 3.5])
    payouts = np.array([3.0, 8.0, 20.0, 50.0, 200.0])
    returns = np.exp(-0.05 + 0.6 * np.log(values))
    curve = fit_value_curve(values, payouts, returns)
    assert (curve.intercept, curve.slope) == pytest.approx((-0.05, 0.6), abs=1e-9)
    assert curve.tickets == 5
    np.testing.assert_allclose(curve.apply(values), returns)


def test_two_expected_values_give_the_weighted_mean_return_of_each() -> None:
    # Two groups determine the two coefficients: each fitted value is the mean of its group,
    # weighted by one over the expected payout.
    values = np.array([1.1, 1.1, 1.1, 2.0, 2.0])
    payouts = np.array([2.0, 4.0, 4.0, 10.0, 5.0])
    returns = np.array([2.5, 0.0, 3.0, 0.0, 6.0])
    low = (2.5 / 2 + 3.0 / 4) / (1 / 2 + 1 / 4 + 1 / 4)
    high = (6.0 / 5) / (1 / 10 + 1 / 5)
    curve = fit_value_curve(values, payouts, returns)
    np.testing.assert_allclose(curve.apply(np.array([1.1, 2.0])), [low, high], rtol=1e-9)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"returns": np.zeros(3)}, "a winner"),
        ({"returns": np.array([1.0, -1.0, 0.0])}, "non-negative"),
        ({"values": np.array([1.1, 0.0, 1.2])}, "must be positive"),
        ({"payouts": np.array([2.0, np.nan, 3.0])}, "must be positive"),
        ({"values": np.full(3, 1.2)}, "do not determine a curve"),
        ({"values": np.array([1.1, 1.2])}, "one payout and one return"),
    ],
)
def test_tickets_that_cannot_fit_a_curve_are_rejected(
    change: dict[str, np.ndarray], message: str
) -> None:
    data = {
        "values": np.array([1.1, 1.3, 1.2]),
        "payouts": np.array([2.0, 4.0, 3.0]),
        "returns": np.array([2.0, 0.0, 0.0]),
        **change,
    }
    with pytest.raises(ValueError, match=message):
        fit_value_curve(data["values"], data["payouts"], data["returns"])


def test_a_curve_needs_finite_coefficients_and_tickets() -> None:
    with pytest.raises(ValueError, match="finite"):
        ValueCurve(np.nan, 1.0, 5)
    with pytest.raises(ValueError, match="at least one"):
        ValueCurve(0.0, 1.0, 0)
