"""Tests for training the combination odds year by year with real boosters."""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import numpy as np
import pyarrow as pa
import pytest

from models.backends.lightgbm_stages import TreeSettings
from models.dataset.combination_arrays import POOLS, CombinationOutcomes, Pool
from models.experiments import combination_odds_walk_forward
from models.experiments.combination_odds import (
    OddsModel,
    PoolSettings,
    fit_odds_model,
    pool_list,
    pool_rows,
    predict_odds,
    stage_orders,
)
from models.experiments.combination_odds_walk_forward import (
    CombinationOddsRun,
    CombinationOddsSettings,
    predict_combination_odds_yearly,
)
from models.market.payout_ratio import PayoutRatio
from models.probability.trio_market_blend import TrioChoice, fit_trio_market_blend
from models.serialization.combination_odds_predictions import (
    PREDICTION_SCHEMA,
    predictions_from_table,
)
from tests.combination_fixtures import (
    WORLD_COLUMNS,
    combination_inputs,
    exponents_of,
    outcomes_of,
    subset,
    usable_times,
    with_older_quotes,
)
from tests.stage_fixtures import StageWorld, stage_world

pytestmark = pytest.mark.integration
YEARS = range(2010, 2017)
FIRST_PLACED = 2012


def _settings(limit: int | None = 1500) -> CombinationOddsSettings:
    trees = TreeSettings(
        {
            "learning_rate": 0.1,
            "num_leaves": 7,
            "min_data_in_leaf": 20,
            "bagging_fraction": 0.7,
            "bagging_freq": 1,
            "num_threads": 1,
            "seed": 0,
            "deterministic": True,
            "force_col_wise": True,
        },
        num_boost_round=15,
        early_stopping_rounds=5,
    )
    pools = {pool: PoolSettings(trees, limit if pool == "trio" else None) for pool in POOLS}
    return CombinationOddsSettings(2, 3, 2, pools)


@pytest.fixture(scope="module")
def world() -> StageWorld:
    return stage_world(YEARS, races_per_year=24, sizes=(8, 9, 6), feature_names=WORLD_COLUMNS)


def _known(world: StageWorld, last_year: int) -> int:
    return int(np.count_nonzero(world.inputs.years < last_year))


def _run(
    world: StageWorld,
    outcomes: CombinationOutcomes | None = None,
    *,
    last_year: int = YEARS[-1],
    **options: object,
) -> CombinationOddsRun:
    chosen = subset(world, np.flatnonzero(world.inputs.years <= last_year).tolist())
    known = _known(world, last_year)
    return predict_combination_odds_yearly(
        combination_inputs(chosen, FIRST_PLACED),
        usable_times(chosen, known),
        outcomes or outcomes_of(chosen, known),
        _settings(),
        **options,  # type: ignore[arg-type]
    )


@pytest.fixture(scope="module")
def result(world: StageWorld) -> CombinationOddsRun:
    return _run(world)


def _year(run: CombinationOddsRun, year: int) -> tuple[pa.Table, Mapping[str, object]]:
    table = run.predictions.filter(pa.compute.equal(run.predictions["test_year"], year))
    return table, next(fold for fold in run.folds if fold["purchase_year"] == year)


def _changed(world: StageWorld, races: list[int], last_year: int) -> CombinationOutcomes:
    """Return other final odds and other winners for the given races."""
    outcomes = outcomes_of(world, _known(world, last_year))
    chosen = set(races)

    def final(lists: tuple[np.ndarray, ...]) -> tuple[np.ndarray, ...]:
        return tuple(v * 3 if race in chosen else v for race, v in enumerate(lists))

    def paid(lists: tuple[np.ndarray | None, ...]) -> tuple[np.ndarray | None, ...]:
        return tuple(
            None if v is None else np.roll(v, 1) * 5 if race in chosen else v
            for race, v in enumerate(lists)
        )

    return replace(
        outcomes,
        final_odds={pool: final(lists) for pool, lists in outcomes.final_odds.items()},
        payouts={pool: paid(lists) for pool, lists in outcomes.payouts.items()},
    )


@pytest.mark.parametrize("year", [2013, 2015])
def test_a_year_ignores_every_result_that_was_not_usable_before_it(
    world: StageWorld, result: CombinationOddsRun, year: int
) -> None:
    years = world.inputs.years
    # The last day of December becomes usable only after the first freeze of January.
    late = [int(np.flatnonzero(years == before)[-1]) for before in (year - 1, year - 2)]
    unknown = [race for race in range(_known(world, YEARS[-1])) if years[race] >= year]
    actual = _year(_run(world, _changed(world, [*unknown, *late], YEARS[-1])), year)
    expected = _year(result, year)

    assert actual[0].equals(expected[0])
    assert actual[1] == expected[1]
    assert expected[1]["races_with_late_labels"] == 4  # two races on each of the two last days


@pytest.mark.parametrize("before", [1, 2])
def test_a_usable_result_changes_the_prediction(
    world: StageWorld, result: CombinationOddsRun, before: int
) -> None:
    race = int(np.flatnonzero(world.inputs.years == 2015 - before)[3])
    changed = _run(world, _changed(world, [race], YEARS[-1]))
    actual, expected = _year(changed, 2015), _year(result, 2015)
    if before == 1:
        # Last year's winners set the ratio and take part in the blend.
        assert actual[1]["pools"] != expected[1]["pools"]
        assert actual[1]["trio_blend"] != expected[1]["trio_blend"]
    else:
        assert not actual[0].equals(expected[0])


def test_only_the_configured_years_train(world: StageWorld, result: CombinationOddsRun) -> None:
    years = world.inputs.years
    old = np.flatnonzero(years == 2011).tolist()
    changed = _run(world, _changed(world, old, YEARS[-1]))
    # 2015 trains on 2012 and 2013, stops early on 2014 and blends 2013 and 2014, whose own
    # expected payouts rest on models of 2011. Only the blend may therefore move.
    actual, expected = _year(changed, 2015), _year(result, 2015)
    assert actual[0].equals(expected[0])
    assert actual[1]["pools"] == expected[1]["pools"]
    assert not _year(changed, 2014)[0].equals(_year(result, 2014)[0])


def test_the_first_year_has_no_blend_and_the_second_uses_the_first(
    world: StageWorld, result: CombinationOddsRun
) -> None:
    assert _year(result, 2012)[1]["trio_blend"] is None
    second, third = (_year(result, year)[1]["trio_blend"] for year in (2013, 2016))
    assert isinstance(second, dict)
    assert isinstance(third, dict)
    assert (second["first_year"], third["first_year"]) == (2012, 2014)
    large = (world.inputs.sizes >= 8) & (world.inputs.years == 2012)
    # One of the two late races of 2012 has eight runners or more, the other has six.
    late = np.flatnonzero(world.inputs.years == 2012)[-2:]
    assert second["races"] == np.count_nonzero(large) - np.count_nonzero(large[late])


def test_the_blend_is_fitted_on_the_expected_payouts_of_earlier_years(
    world: StageWorld, result: CombinationOddsRun
) -> None:
    saved = predictions_from_table(result.predictions, range(2012, 2017))
    inputs, outcomes = combination_inputs(world, FIRST_PLACED), outcomes_of(world)
    years = world.inputs.years
    late = set(
        np.flatnonzero(years == 2013)[-2:].tolist() + np.flatnonzero(years == 2012)[-2:].tolist()
    )
    choices = []
    for index, name in enumerate(saved.race_ids):
        race = world.inputs.race_ids.index(name)
        if years[race] not in (2012, 2013) or race in late:
            continue
        fold = _year(result, int(years[race]))[1]
        entry = fold["pools"]["trio"]["payout_ratio"]  # type: ignore[index]
        ratio = PayoutRatio(tuple(entry["edges"]), tuple(entry["ratios"]), tuple(entry["hits"]))
        paid = outcomes.payouts["trio"][race]
        assert paid is not None
        choices.append(
            TrioChoice(
                pool_list(stage_orders(inputs, race), "trio"),
                ratio.apply(saved.odds["trio"][index].astype(np.float64)),
                int(np.argmax(paid)),
            )
        )
    expected = fit_trio_market_blend(choices)
    actual = _year(result, 2014)[1]["trio_blend"]
    assert isinstance(actual, dict)
    assert actual["races"] == len(choices)
    assert (actual["model"], actual["market"]) == pytest.approx((expected.model, expected.market))


def test_each_sample_is_seeded_by_its_own_two_years(world: StageWorld) -> None:
    seen: list[object] = []

    def recording(*args: object, **options: object) -> object:
        seen.append((args[0], options["seeds"]))
        return fit_odds_model(*args, **options)  # type: ignore[arg-type]

    with patch.object(combination_odds_walk_forward, "fit_odds_model", recording):
        _run(world, last_year=2013)
    first = [(0, 2012, 2010), (0, 2012, 2011)]
    second = [(0, 2013, 2010), (0, 2013, 2011), (0, 2013, 2012)]
    assert seen == [(pool, seeds) for seeds in (first, second) for pool in POOLS]


def test_a_dead_heat_stays_out_of_the_blend_but_counts_for_the_ratio(
    world: StageWorld, result: CombinationOddsRun
) -> None:
    race = int(np.flatnonzero((world.inputs.years == 2012) & (world.inputs.sizes >= 8))[2])
    finish = world.finish.copy()
    rows = slice(world.inputs.offsets[race], world.inputs.offsets[race + 1])
    finish[rows] = np.where(finish[rows] == 4, 3, finish[rows])
    folds = [_year(run, 2013)[1] for run in (_run(replace(world, finish=finish)), result)]
    blends = [fold["trio_blend"] for fold in folds]
    hits = [sum(fold["pools"]["trio"]["payout_ratio"]["hits"]) for fold in folds]  # type: ignore[index]
    assert isinstance(blends[0], dict)
    assert isinstance(blends[1], dict)
    assert blends[0]["races"] == blends[1]["races"] - 1
    assert hits[0] == hits[1] + 1


def test_the_same_inputs_give_the_same_run_and_a_shorter_one_its_beginning(
    world: StageWorld, result: CombinationOddsRun
) -> None:
    again = _run(world)
    assert again.predictions.equals(result.predictions)
    assert again.folds == result.folds

    shorter = _run(world, last_year=2014)
    assert [fold["purchase_year"] for fold in shorter.folds] == [2012, 2013, 2014]
    assert shorter.folds == result.folds[:3]
    assert shorter.predictions.equals(result.predictions.slice(0, shorter.predictions.num_rows))


def test_predictions_follow_the_format_and_beat_the_base_price(
    world: StageWorld, result: CombinationOddsRun
) -> None:
    assert result.predictions.schema.equals(PREDICTION_SCHEMA)
    predictions = predictions_from_table(result.predictions, range(2012, 2017))
    large = (world.inputs.sizes >= 8) & (world.inputs.years >= 2012)
    assert predictions.race_ids == tuple(
        name for name, kept in zip(world.inputs.race_ids, large.tolist(), strict=True) if kept
    )
    outcomes = outcomes_of(world)
    races = np.flatnonzero(large).tolist()
    # The fixture pays wide 2.5 times the share of a pair, which the base price does not know.
    base = combination_inputs(world, FIRST_PLACED).quinella.odds
    errors = np.concatenate(
        [
            np.log(odds) - np.log(outcomes.final_odds["wide"][race])
            for odds, race in zip(predictions.odds["wide"], races, strict=True)
        ]
    )
    naive = np.concatenate(
        [np.log(base[race]) - np.log(outcomes.final_odds["wide"][race]) for race in races]
    )
    assert np.sqrt(np.mean(errors**2)) < np.sqrt(np.mean(naive**2)) / 2


def test_neither_folds_nor_progress_hold_an_error(world: StageWorld) -> None:
    reported: list[Mapping[str, object]] = []
    run = _run(world, last_year=2013, progress=reported.append)
    assert [set(values) for values in reported] == [
        {"year", "quinella_iterations", "wide_iterations", "trio_iterations", "year_seconds"}
    ] * 2
    fold = run.folds[1]
    assert set(fold) == {
        "purchase_year",
        "predicted_races",
        "market_exponents",
        "pools",
        "trio_blend",
        "races_with_late_labels",
        "last_label_usable_after",
    }
    pools = fold["pools"]
    assert isinstance(pools, dict)
    assert set(pools["trio"]) == {
        "iterations",
        "train_rows",
        "early_stopping_rows",
        "payout_ratio",
    }
    assert pools["trio"]["early_stopping_rows"] <= 1500
    assert pools["trio"]["train_rows"] <= 3000


def test_delayed_inputs_are_predicted_by_the_same_models(
    world: StageWorld, result: CombinationOddsRun
) -> None:
    placed = subset(world, np.flatnonzero(world.inputs.years >= FIRST_PLACED).tolist())
    same = _run(world, delayed=combination_inputs(placed, FIRST_PLACED))
    assert same.delayed is not None
    assert same.delayed.equals(result.predictions)
    assert same.predictions.equals(result.predictions)

    without_last = subset(placed, np.flatnonzero(placed.inputs.years < 2016).tolist())
    with pytest.raises(ValueError, match="every predicted year"):
        _run(world, delayed=combination_inputs(without_last, FIRST_PLACED))


def test_delayed_predictions_come_from_the_older_quotes(world: StageWorld) -> None:
    placed = subset(world, np.flatnonzero(world.inputs.years >= FIRST_PLACED).tolist())
    late = combination_inputs(with_older_quotes(placed), FIRST_PLACED)
    models: list[OddsModel] = []

    def recording(*args: object, **options: object) -> OddsModel:
        models.append(fit_odds_model(*args, **options))  # type: ignore[arg-type]
        return models[-1]

    with patch.object(combination_odds_walk_forward, "fit_odds_model", recording):
        run = _run(world, delayed=late)
    assert run.delayed is not None
    assert not run.delayed.equals(run.predictions)
    saved = predictions_from_table(run.delayed, range(2012, 2017))
    races = np.flatnonzero((placed.inputs.years == 2016) & (placed.inputs.sizes >= 8))
    rows = pool_rows(late, races)
    first = saved.race_ids.index(placed.inputs.race_ids[int(races[0])])
    # The last three models are those of 2016, trained on the normal quotes only.
    pools: Any = run.folds[-1]["pools"]
    for model in models[-3:]:
        assert pools[model.pool]["iterations"] == model.booster.iterations > 1
        part = rows[model.pool]
        expected = part.restore(predict_odds(model.pool, model.booster, part.features))
        for actual, wanted in zip(saved.odds[model.pool][first:], expected, strict=True):
            np.testing.assert_array_equal(actual, wanted)


def test_folds_record_what_their_models_used(world: StageWorld, result: CombinationOddsRun) -> None:
    years, sizes = world.inputs.years, world.inputs.sizes
    outcomes = outcomes_of(world)
    fold = _year(result, 2015)[1]
    late = set(np.flatnonzero(years == 2014)[-2:]) | set(np.flatnonzero(years == 2013)[-2:])
    used = [race for race in range(len(years)) if race not in late]

    def rows(pool: Pool, chosen: list[int]) -> int:
        smallest = 5 if pool == "quinella" else 8
        return sum(
            len(outcomes.final_odds[pool][race])
            for race in used
            if years[race] in chosen and sizes[race] >= smallest
        )

    assert fold["market_exponents"] == list(exponents_of(2015))
    assert fold["predicted_races"] == np.count_nonzero((years == 2015) & (sizes >= 8))
    pools: Any = fold["pools"]
    for pool in ("quinella", "wide"):
        assert pools[pool]["train_rows"] == rows(pool, [2012, 2013])
        assert pools[pool]["early_stopping_rows"] == rows(pool, [2014])
        assert 1 <= pools[pool]["iterations"] <= 15
    assert pools["trio"]["train_rows"] == sum(
        min(rows("trio", [year]), 1500) for year in (2012, 2013)
    )
    assert pools["trio"]["early_stopping_rows"] == min(rows("trio", [2014]), 1500)
    # Every race with a winner counts for the ratio, small fields for the quinella only.
    settled = [race for race in used if years[race] == 2014]
    assert sum(pools["quinella"]["payout_ratio"]["hits"]) == len(settled)
    assert sum(pools["trio"]["payout_ratio"]["hits"]) == sum(sizes[race] >= 8 for race in settled)
    last = max(usable_times(world, len(years))[race] for race in used if years[race] < 2015)
    assert fold["last_label_usable_after"] == last.isoformat()


def test_an_unsettled_race_trains_the_odds_but_not_the_ratio_or_the_blend(
    world: StageWorld, result: CombinationOddsRun
) -> None:
    known = _known(world, YEARS[-1])
    outcomes = outcomes_of(world, known)
    race = int(np.flatnonzero((world.inputs.years == 2012) & (world.inputs.sizes >= 8))[2])
    unsettled = replace(
        outcomes,
        payouts={
            pool: tuple(None if index == race else values for index, values in enumerate(lists))
            for pool, lists in outcomes.payouts.items()
        },
    )
    actual, expected = _year(_run(world, unsettled), 2013), _year(result, 2013)
    assert actual[0].equals(expected[0])
    pools: list[Any] = [side[1]["pools"] for side in (actual, expected)]
    for pool in POOLS:
        assert pools[0][pool]["early_stopping_rows"] == pools[1][pool]["early_stopping_rows"]
        hits = [sum(side[pool]["payout_ratio"]["hits"]) for side in pools]
        assert hits[0] == hits[1] - (3 if pool == "wide" else 1)
    blends: list[Any] = [side[1]["trio_blend"] for side in (actual, expected)]
    assert blends[0]["races"] == blends[1]["races"] - 1


def test_results_must_end_before_the_last_year(world: StageWorld) -> None:
    inputs = combination_inputs(world, FIRST_PLACED)
    everything = len(world.inputs.race_ids)
    with pytest.raises(ValueError, match="exactly the races before the last year"):
        predict_combination_odds_yearly(
            inputs, usable_times(world, everything), outcomes_of(world), _settings()
        )
    known = _known(world, YEARS[-1])
    shifted = subset(world, list(range(1, known + 1)))
    with pytest.raises(ValueError, match="exactly the races before the last year"):
        predict_combination_odds_yearly(
            inputs, usable_times(world, known), outcomes_of(shifted), _settings()
        )
    without_places = combination_inputs(world, YEARS[-1] + 1)
    with pytest.raises(ValueError, match="no purchase year has place models"):
        predict_combination_odds_yearly(
            without_places, usable_times(world, known), outcomes_of(world, known), _settings()
        )
    with pytest.raises(ValueError, match="must be positive"):
        replace(_settings(), training_years=0)
    with pytest.raises(ValueError, match="cover every pool"):
        replace(_settings(), pools={})
