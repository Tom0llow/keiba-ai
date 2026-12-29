"""Tests for the ratio of paid to predicted returns by odds band."""

import numpy as np
import pytest

from models.market.payout_ratio import PayoutRatio, fit_payout_ratio

ODDS = np.array([2.0, 4.0, 10.0, 20.0, 100.0, 200.0])
PAID = np.array([1.0, 5.0, 9.0, 12.0, 60.0, 90.0])


def test_each_band_scales_its_predictions_to_what_its_winners_paid() -> None:
    ratio = fit_payout_ratio(ODDS, PAID, bands=3)
    assert ratio.hits == (2, 2, 2)
    np.testing.assert_allclose(ratio.ratios, [6 / 6, 21 / 30, 150 / 300])
    # The limits are the quantiles of the log odds, so shuffled winners change nothing.
    np.testing.assert_allclose(ratio.edges, np.quantile(np.log(ODDS), [1 / 3, 2 / 3]))
    assert fit_payout_ratio(ODDS[::-1], PAID[::-1], bands=3) == ratio
    # Over the fitted winners the expected payouts add up to the paid ones.
    assert ratio.apply(ODDS).sum() == pytest.approx(PAID.sum())


def test_a_value_on_an_edge_belongs_to_the_band_above_and_outer_bands_are_open() -> None:
    ratio = PayoutRatio((np.log(4.0), np.log(16.0)), (0.5, 1.0, 2.0), (1, 1, 1))
    odds = np.array([0.1, 3.9, 4.0, 15.9, 16.0, 1e6])
    np.testing.assert_allclose(ratio.apply(odds), [0.05, 1.95, 4.0, 15.9, 32.0, 2e6])


def test_one_band_is_one_ratio() -> None:
    ratio = fit_payout_ratio(ODDS, PAID, bands=1)
    assert ratio.edges == ()
    assert ratio.ratios == pytest.approx((PAID.sum() / ODDS.sum(),))


@pytest.mark.parametrize(
    ("odds", "paid", "bands", "message"),
    [
        (ODDS, PAID[:-1], 3, "one payout per predicted value"),
        (ODDS, PAID, 0, "one payout per predicted value"),
        (ODDS * 0, PAID, 3, "positive odds and payouts"),
        (ODDS, PAID * 0, 3, "positive odds and payouts"),
        (ODDS[:2], PAID[:2], 3, "a winner in every band"),
        (np.full(6, 5.0), PAID, 3, "a winner in every band"),
    ],
)
def test_winners_that_cannot_fill_the_bands_are_rejected(
    odds: np.ndarray, paid: np.ndarray, bands: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        fit_payout_ratio(odds, paid, bands=bands)


@pytest.mark.parametrize(
    ("edges", "ratios", "hits", "message"),
    [
        ((1.0,), (1.0,), (1,), "one ratio and one count per band"),
        ((2.0, 1.0), (1.0, 1.0, 1.0), (1, 1, 1), "strictly increasing"),
        ((1.0,), (1.0, 0.0), (1, 1), "must be positive"),
        ((1.0,), (1.0, 1.0), (1, 0), "at least one winner"),
        ((float("nan"),), (1.0, 1.0), (1, 1), "finite"),
    ],
)
def test_malformed_ratios_are_rejected(
    edges: tuple[float, ...], ratios: tuple[float, ...], hits: tuple[int, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        PayoutRatio(edges, ratios, hits)
