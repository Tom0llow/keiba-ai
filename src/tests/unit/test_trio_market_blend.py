"""Tests for blending the stage models with the predicted trio market."""

from itertools import permutations

import numpy as np
import pytest

from make_features.asof_history.combinations import runner_trios
from models.dataset.stage_arrays import offsets_of_sizes
from models.probability.conditional_logit import fit_conditional_logit
from models.probability.ordered_top3 import (
    combine_stages,
    expand_win_strengths,
    orders_from_trifecta,
    top3_marginals,
)
from models.probability.plackett_luce import OrderProbabilities
from models.probability.trio_market_blend import (
    TrioChoice,
    TrioMarketBlend,
    blend_trio_market,
    fit_trio_market_blend,
)

WIN = np.array([0.4, 0.3, 0.2, 0.1])
MARKET = np.array([0.25, 0.35, 0.3, 0.1])
PAYOUTS = np.array([2.0, 5.0, 8.0, 20.0])  # trios 012, 013, 023 and 123


def _model() -> OrderProbabilities:
    second = np.log(WIN) + np.arange(16.0).reshape(4, 4) / 20
    return combine_stages(WIN, second, np.log(WIN[::-1]))


def _market() -> OrderProbabilities:
    return expand_win_strengths(MARKET, 0.9 * np.log(MARKET), 0.8 * np.log(MARKET))


def test_the_blend_matches_a_direct_calculation_of_every_order() -> None:
    model, market = _model(), _market()
    blend = TrioMarketBlend(0.9, 0.2)
    share = 1 / PAYOUTS / np.sum(1 / PAYOUTS)
    expected = np.zeros((4, 4, 4))
    for row, trio in enumerate([(0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3)]):
        total = sum(market.trifecta[order] for order in permutations(trio))
        for order in permutations(trio):
            priced = market.trifecta[order] / total * share[row]
            expected[order] = model.trifecta[order] ** 0.9 * priced**0.2
    expected /= expected.sum()

    actual = blend_trio_market(model, market, PAYOUTS, blend)
    np.testing.assert_allclose(actual.trifecta, expected, atol=1e-15)
    np.testing.assert_allclose(actual.exacta, expected.sum(axis=2), atol=1e-15)
    np.testing.assert_allclose(actual.quinella, actual.exacta + actual.exacta.T, atol=1e-15)
    marginals = top3_marginals(actual)
    assert marginals.win.sum() == pytest.approx(1)
    assert marginals.top3.sum() == pytest.approx(3)
    assert actual.trifecta[0, 0, 1] == actual.trifecta[1, 0, 0] == actual.trifecta[0, 1, 0] == 0


def test_full_weight_on_one_side_returns_that_side() -> None:
    model, market = _model(), _market()
    alone = blend_trio_market(model, market, PAYOUTS, TrioMarketBlend(1.0, 0.0))
    np.testing.assert_allclose(alone.trifecta, model.trifecta, atol=1e-15)

    priced = blend_trio_market(model, market, PAYOUTS, TrioMarketBlend(0.0, 1.0))
    share = 1 / PAYOUTS / np.sum(1 / PAYOUTS)
    np.testing.assert_allclose(priced.trio[runner_trios(4)], share, atol=1e-15)
    # Within a trio the win market decides the order.
    assert priced.trifecta[1, 0, 2] / priced.trifecta[2, 1, 0] == pytest.approx(
        market.trifecta[1, 0, 2] / market.trifecta[2, 1, 0]
    )


@pytest.mark.parametrize(
    ("payouts", "message"),
    [
        (PAYOUTS[:3], "same horses"),
        (np.array([2.0, 5.0, 0.0, 20.0]), "must be positive"),
        (np.array([2.0, 5.0, np.nan, 20.0]), "must be positive"),
    ],
)
def test_payouts_must_price_every_trio(payouts: np.ndarray, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        blend_trio_market(_model(), _market(), payouts, TrioMarketBlend(1.0, 0.1))


def test_the_fit_recovers_the_weights_that_drew_the_winners() -> None:
    rng = np.random.default_rng(4)
    races = []
    for _ in range(4000):
        probability, price = (np.exp(rng.normal(0, 1, 10)) for _ in range(2))
        probability = probability / probability.sum()
        score = 0.8 * np.log(probability) - 0.3 * np.log(price)
        winner = int(np.argmax(score + rng.gumbel(size=10)))
        races.append(TrioChoice(probability, price, winner))
    blend = fit_trio_market_blend(races)
    assert blend.model == pytest.approx(0.8, abs=0.07)
    assert blend.market == pytest.approx(0.3, abs=0.07)


def test_a_vanishing_probability_does_not_stop_the_fit() -> None:
    rng = np.random.default_rng(1)
    races = [
        TrioChoice(
            np.array([0.0, 2e-4, 0.9998]), np.exp(rng.normal(0, 1, 3)), int(rng.integers(1, 3))
        )
        for _ in range(200)
    ]
    actual = fit_trio_market_blend(races)
    # Below 1e-9 every probability counts as 1e-9; above it, none is changed.
    features = [
        np.stack((np.log(np.maximum(race.probabilities, 1e-9)), -np.log(race.expected_payouts)), 1)
        for race in races
    ]
    chosen = np.concatenate([np.arange(3) == race.winner for race in races])
    expected = fit_conditional_logit(
        np.concatenate(features), chosen, offsets_of_sizes(np.full(200, 3))
    )
    assert (actual.model, actual.market) == pytest.approx(expected, rel=1e-9)
    with pytest.raises(ValueError, match="at least one race"):
        fit_trio_market_blend([])


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda table: table[:2], "finite cube"),
        (lambda table: np.where(table == table.max(), np.nan, table), "finite cube"),
        (lambda table: table * 2, "distribution of distinct horses"),
        (lambda table: np.roll(table, 1, axis=2), "distribution of distinct horses"),
        (lambda table: np.where(table > 0, table, -1e-12), "distribution of distinct horses"),
    ],
)
def test_only_an_ordered_distribution_has_orders(change, message: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError, match=message):
        orders_from_trifecta(change(_model().trifecta))
