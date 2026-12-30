"""Tests for the features, targets and prices of the combination odds."""

from collections.abc import Mapping
from dataclasses import replace
from itertools import combinations
from unittest.mock import patch

import numpy as np
import pytest

from models.backends.lightgbm_stages import StageBooster, TreeSettings
from models.dataset.combination_arrays import POOLS, Pool, QuinellaQuotes
from models.experiments import combination_odds
from models.experiments.combination_odds import (
    FEATURE_COLUMNS,
    PAYBACK,
    CombinationInputs,
    OddsModel,
    PoolSettings,
    base_prices,
    blended_orders,
    fit_odds_model,
    market_orders,
    pool_rows,
    pool_stage_columns,
    predict_odds,
    row_weights,
    stage_orders,
)
from models.probability.ordered_top3 import expand_win_strengths
from models.probability.trio_market_blend import TrioMarketBlend, blend_trio_market
from tests.combination_fixtures import WORLD_COLUMNS, combination_inputs, exponents_of
from tests.stage_fixtures import stage_world

WORLD = stage_world([2014], races_per_year=3, sizes=(8, 6, 9), feature_names=WORLD_COLUMNS)
INPUTS = combination_inputs(WORLD, 2014)
SIZES = WORLD.inputs.sizes.tolist()
# Written out on purpose: the columns and their order are part of the model (ADR-064).
HORSE_COLUMNS = ("m5_lp", "m5_l2", "mv_m30", "mv_m120", "early_rel")
RACE_COLUMNS = ("m5_tw", "m5_tq", "surf", "cls", "ent", "fav_lq")


def _with_shares(shares: list[float], race: int) -> CombinationInputs:
    """Return the inputs with other win market shares in one race."""
    values = INPUTS.predictions.log_market_share.copy()
    values[INPUTS.rows(race)] = np.log(np.array(shares) / sum(shares))
    return replace(INPUTS, predictions=replace(INPUTS.predictions, log_market_share=values))


class _Constant:
    """Stand in for a booster that returns the same score everywhere."""

    best_iteration = 1

    def __init__(self, value: float) -> None:
        self._value = value

    def predict(self, data: object, *, num_iteration: int | None = None) -> np.ndarray:
        return np.full(len(data), self._value)  # type: ignore[arg-type]


def test_rows_compare_each_pair_with_the_favoured_horse_first() -> None:
    race = 0
    size = SIZES[race]
    rows = INPUTS.rows(race)
    predictions = INPUTS.predictions
    share = predictions.log_market_share[rows]
    odds = INPUTS.quinella.odds[race]
    ranked = sorted(range(size), key=lambda horse: -share[horse])
    listed = list(combinations(range(size), 2))
    win = np.exp(share)
    second, third = exponents_of(2014)
    market = expand_win_strengths(win / win.sum(), second * share, third * share)
    final = 1 / predictions.final_win_odds[rows]
    horse = np.stack(
        [
            share,
            np.log(final / final.sum()),
            predictions.log_win[rows],
            *(WORLD.inputs.column(name)[rows] for name in HORSE_COLUMNS),
        ],
        axis=1,
    )
    shared = [size, *(WORLD.inputs.column(name)[rows][0] for name in RACE_COLUMNS)]
    quoted = np.log(1 / odds / np.sum(1 / odds))

    actual = pool_rows(INPUTS, [race])
    for pool, implied, base in (
        ("quinella", market.quinella, None),
        ("wide", market.wide, np.log(3)),
    ):
        part = actual[pool]  # type: ignore[index]
        assert part.features.dtype == np.float32
        assert part.features.shape == (28, 26)
        for row, (a, b) in enumerate(combinations(range(size), 2)):
            first, second = ranked[a], ranked[b]
            place = listed.index((min(first, second), max(first, second)))
            logged = np.log(implied[first, second])
            expected = [
                quoted[place] if base is None else logged - base,
                logged,
                quoted[place],
                *horse[first],
                *horse[second],
                *shared,
            ]
            assert part.positions[row] == place
            np.testing.assert_allclose(part.features[row], expected, rtol=1e-6)


def test_rows_of_a_trio_hold_its_three_pairs_and_horses() -> None:
    race = 2
    size = SIZES[race]
    rows = INPUTS.rows(race)
    share = INPUTS.predictions.log_market_share[rows]
    ranked = sorted(range(size), key=lambda horse: -share[horse])
    pairs, trios = (list(combinations(range(size), count)) for count in (2, 3))
    odds = INPUTS.quinella.odds[race]
    quoted = np.log(1 / odds / np.sum(1 / odds))
    market = market_orders(INPUTS, race)

    part = pool_rows(INPUTS, [race])["trio"]
    assert part.features.shape == (84, 35)
    for row, members in enumerate(combinations(range(size), 3)):
        chosen = [ranked[member] for member in members]
        sides = [quoted[pairs.index((min(p), max(p)))] for p in combinations(chosen, 2)]
        assert part.positions[row] == trios.index(tuple(sorted(chosen)))
        np.testing.assert_allclose(part.features[row, 0], np.log(market.trio[tuple(chosen)]), 1e-6)
        np.testing.assert_allclose(part.features[row, 1:4], sides, rtol=1e-6)
        np.testing.assert_allclose(part.features[row, 4:28:8], share[chosen], rtol=1e-6)
        assert part.features[row, 28] == size


def test_horses_with_equal_shares_rank_by_their_number() -> None:
    inputs = _with_shares([1, 2, 2, 5, 1, 1, 2, 3], 0)
    part = pool_rows(inputs, [0])["quinella"]
    ranked = [3, 7, 1, 2, 6, 0, 4, 5]
    pairs = list(combinations(range(8), 2))
    expected = [
        pairs.index((min(ranked[a], ranked[b]), max(ranked[a], ranked[b])))
        for a, b in combinations(range(8), 2)
    ]
    assert part.positions.tolist() == expected


@pytest.mark.parametrize("pool", POOLS)
def test_every_feature_names_the_stage_column_it_comes_from(pool: Pool) -> None:
    names = pool_stage_columns(pool)
    before = pool_rows(INPUTS, [0])[pool].features
    assert before.shape[1] == len(names)
    for column in FEATURE_COLUMNS:
        features = INPUTS.stage.features.copy()
        features[:, INPUTS.stage.feature_names.index(column)] += 1000
        changed = replace(INPUTS, stage=replace(INPUTS.stage, features=features))
        after = pool_rows(changed, [0])[pool].features
        same = (after == before) | (np.isnan(after) & np.isnan(before))
        moved = np.flatnonzero(~same.all(axis=0)).tolist()
        assert moved == [place for place, name in enumerate(names) if name == column]


def test_small_fields_have_quinella_rows_only() -> None:
    rows = pool_rows(INPUTS, [0, 1, 2])
    assert rows["quinella"].races.tolist() == [0, 1, 2]
    assert rows["wide"].races.tolist() == rows["trio"].races.tolist() == [0, 2]
    assert np.diff(rows["quinella"].offsets).tolist() == [28, 15, 36]


def test_lists_survive_the_order_of_the_rows() -> None:
    rows = pool_rows(INPUTS, [0, 1, 2])["quinella"]
    lists: list[np.ndarray] = [
        np.arange(count) + 100.0 * race for race, count in enumerate((28, 15, 36))
    ]
    aligned = rows.align(lists)
    assert aligned[0] == rows.positions[0]
    for expected, actual in zip(lists, rows.restore(aligned), strict=True):
        np.testing.assert_array_equal(actual, expected)
    assert rows.of_races(np.array([True, False, True])).sum() == 28 + 36
    with pytest.raises(ValueError, match="one value per combination"):
        rows.align(lists[::-1])


def test_an_unpriced_pair_takes_the_share_of_the_win_market() -> None:
    odds = INPUTS.quinella.odds[0].copy()
    odds[4] = np.nan
    market = market_orders(INPUTS, 0)
    base = base_prices("quinella", market, odds)
    known = np.delete(np.arange(28), 4)
    low, high = np.triu_indices(8, 1)

    assert base[4] == pytest.approx(np.log(market.quinella[low[4], high[4]]))
    np.testing.assert_allclose(np.exp(base[known]).sum(), 1)
    nobody = base_prices("quinella", market, np.full(28, np.nan))
    np.testing.assert_allclose(np.exp(nobody).sum(), 1)

    quotes = QuinellaQuotes(INPUTS.quinella.race_ids, (odds, *INPUTS.quinella.odds[1:]))
    rows = pool_rows(replace(INPUTS, quinella=quotes), [0])
    unpriced = rows["quinella"].positions == 4
    assert np.isnan(rows["quinella"].features[unpriced, 2]).all()
    assert np.isfinite(rows["quinella"].features[:, 0]).all()
    # Six of the 56 trios contain that pair.
    assert np.isnan(rows["trio"].features[:, 1:4]).sum() == 6


def test_a_prediction_is_the_payback_over_the_corrected_share() -> None:
    features = pool_rows(INPUTS, [0])["trio"].features
    booster = StageBooster(_Constant(0.2), 1)
    actual = predict_odds("trio", booster, features)
    assert actual.dtype == np.float32
    np.testing.assert_allclose(actual, 0.75 / np.exp(features[:, 0] + 0.2), rtol=1e-6)


def _settings(limit: int | None) -> PoolSettings:
    return PoolSettings(TreeSettings({"seed": 0}, 5, 2), limit)


def _fit(limit: int | None, seeds: list[tuple[int, ...]]) -> tuple[Mapping[str, np.ndarray], float]:
    """Fit on two copies of a race and one unpriced row, and return what the booster saw."""
    part = pool_rows(INPUTS, [2])["trio"]
    odds = np.linspace(5, 500, len(part.features)).astype(np.float32)
    odds[7] = np.nan
    seen: dict[str, np.ndarray] = {}

    def fake(
        features: np.ndarray,
        target: np.ndarray,
        valid: np.ndarray,
        *rest: object,
        **weights: object,
    ) -> StageBooster:
        seen.update(features=features, target=target, valid=valid)
        seen["weights"] = weights["train_weights"]  # type: ignore[assignment]
        seen["valid_weights"] = weights["valid_weights"]  # type: ignore[assignment]
        return StageBooster(_Constant(0.0), 1)

    def fit(bands: int, winners: np.ndarray, paid: np.ndarray) -> OddsModel:
        with patch.object(combination_odds, "fit_regression_booster", fake):
            return fit_odds_model(
                "trio",
                [(part.features, odds), (part.features, odds)],
                (part.features, odds),
                (winners, paid),
                _settings(limit),
                seeds=seeds,
                payout_ratio_bands=bands,
            )

    model = fit(1, part.features[:4], np.array([10.0, 20.0, 30.0, 40.0]))
    expected = 100.0 / np.sum(PAYBACK["trio"] / np.exp(part.features[:4, 0].astype(float)))
    assert model.payout_ratio.ratios[0] == pytest.approx(expected, rel=1e-6)
    # The bands start from the stored float32 odds, or a saved value could change its band.
    stored = predict_odds("trio", model.booster, part.features[:12]).astype(np.float64)
    banded = fit(6, part.features[:12], np.linspace(10.0, 120.0, 12)).payout_ratio
    edges = np.quantile(np.log(stored), np.arange(1, 6) / 6)
    assert banded.edges == pytest.approx(tuple(edges.tolist()), rel=1e-13)
    assert seen["target"].dtype == np.float32
    assert model.train_rows == len(seen["features"])
    assert model.early_stopping_rows == len(seen["valid"])
    return seen, float(odds[0])


def test_training_drops_unpriced_rows_and_weighs_by_the_base_price() -> None:
    seen, first_odds = _fit(None, [(0,), (1,), (2,)])
    features = seen["features"]
    assert features.shape == (2 * 83, 35)
    assert seen["valid"].shape == (83, 35)
    assert seen["target"][0] == pytest.approx(np.log(0.75 / first_odds) - features[0, 0], rel=1e-5)
    np.testing.assert_allclose(
        seen["weights"], np.exp(np.maximum(features[:, 0], -12) / 2), rtol=1e-6
    )
    np.testing.assert_allclose(
        seen["valid_weights"], np.exp(np.maximum(seen["valid"][:, 0], -12) / 2), rtol=1e-6
    )


def test_weights_fall_with_the_price_down_to_a_floor() -> None:
    weights = row_weights(np.array([0.5, 0.0, -2.0, -12.0, -20.0]))
    np.testing.assert_allclose(weights, np.exp([0.0, 0.0, -1.0, -6.0, -6.0]))


def test_each_race_uses_the_exponents_of_its_year() -> None:
    world = stage_world([2014, 2015], races_per_year=1, feature_names=WORLD_COLUMNS)
    inputs = combination_inputs(world, 2014)
    for race, year in enumerate((2014, 2015)):
        share = inputs.predictions.log_market_share[inputs.rows(race)]
        second, third = exponents_of(year)
        win = np.exp(share)
        expected = expand_win_strengths(win / win.sum(), second * share, third * share)
        np.testing.assert_array_equal(market_orders(inputs, race).trifecta, expected.trifecta)


def test_a_sample_keeps_the_row_order_and_depends_on_its_own_seed_only() -> None:
    whole = np.nan_to_num(_fit(None, [(0,), (1,), (2,)])[0]["features"][:83])
    seen = np.nan_to_num(_fit(30, [(0,), (1,), (2,)])[0]["features"])
    other = np.nan_to_num(_fit(30, [(9,), (1,), (2,)])[0]["features"])
    assert seen.shape == (60, 35)
    assert _fit(30, [(0,), (1,), (2,)])[0]["valid"].shape == (30, 35)
    kept = [int(np.flatnonzero((whole == row).all(axis=1))[0]) for row in seen[:30]]
    assert kept == sorted(kept)
    assert not np.array_equal(seen[:30], other[:30])
    np.testing.assert_array_equal(seen[30:], other[30:])


def test_the_blend_starts_from_the_stage_models_and_orders_by_the_market() -> None:
    payouts = np.linspace(10, 300, 56)
    blend = TrioMarketBlend(0.9, 0.2)
    actual = blended_orders(INPUTS, 0, payouts, blend)
    expected = blend_trio_market(stage_orders(INPUTS, 0), market_orders(INPUTS, 0), payouts, blend)
    np.testing.assert_array_equal(actual.trifecta, expected.trifecta)
    alone = blended_orders(INPUTS, 0, payouts, TrioMarketBlend(1.0, 0.0))
    np.testing.assert_allclose(alone.trifecta, stage_orders(INPUTS, 0).trifecta, atol=1e-15)


def test_inputs_must_describe_the_same_runners() -> None:
    predictions, quinella = INPUTS.predictions, INPUTS.quinella
    renamed = ("other", *predictions.horse_ids[1:])
    cases: list[tuple[dict[str, object], str]] = [
        ({"predictions": replace(predictions, horse_ids=renamed)}, "cover the same runners"),
        ({"quinella": QuinellaQuotes(quinella.race_ids[:2], quinella.odds[:2])}, "same runners"),
        ({"quinella": QuinellaQuotes(quinella.race_ids, quinella.odds[::-1])}, "one value per"),
        ({"market_exponents": {}}, "market exponents"),
    ]
    for change, message in cases:
        with pytest.raises(ValueError, match=message):
            replace(INPUTS, **change)  # type: ignore[arg-type]
    without = replace(predictions, second_scores=(None, *predictions.second_scores[1:]))
    with pytest.raises(ValueError, match="no place prediction"):
        stage_orders(replace(INPUTS, predictions=without), 0)
    with pytest.raises(ValueError, match="positive integer"):
        _settings(0)
