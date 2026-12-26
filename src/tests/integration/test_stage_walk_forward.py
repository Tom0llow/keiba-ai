"""Tests that train real boosters year by year and look at what each year could know."""

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pytest

from models.backends.lightgbm_stages import TreeSettings
from models.dataset.stage_arrays import StageInputs, StageLabels, WinnerOutputs
from models.experiments import stage_walk_forward
from models.experiments.stage_models import (
    PlaceModels,
    StageTreeSettings,
    WinnerModel,
    fit_places,
    fit_winner,
)
from models.experiments.stage_walk_forward import (
    WalkForwardResult,
    WalkForwardSettings,
    predict_yearly,
)
from tests.stage_fixtures import StageWorld, stage_world

pytestmark = pytest.mark.integration
YEARS = range(2010, 2016)
_PARAMETERS = {
    "learning_rate": 0.1,
    "num_leaves": 7,
    "min_data_in_leaf": 20,
    "feature_fraction": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "num_threads": 1,
    "seed": 0,
    "deterministic": True,
    "force_col_wise": True,
}
SETTINGS = WalkForwardSettings(
    winner_train_start_year=2010,
    winner_first_year=2012,
    stage_first_year=2014,
    last_year=2015,
    trees=StageTreeSettings(*(TreeSettings(_PARAMETERS, 60, 10) for _ in range(4))),
)


@pytest.fixture(scope="module")
def world() -> StageWorld:
    return stage_world(YEARS, races_per_year=150)


@pytest.fixture(scope="module")
def result(world: StageWorld) -> WalkForwardResult:
    return predict_yearly(world.inputs, world.labels(2015), SETTINGS)


def _year(result: WalkForwardResult, year: int) -> pa.Table:
    return result.predictions.filter(pc.equal(result.predictions["test_year"], year))


def _reversed(world: StageWorld, races: np.ndarray) -> StageLabels:
    """Return the labels before 2015 with the finishing order of some races turned around."""
    finish, odds = world.finish.copy(), world.final_odds.copy()
    for race in np.flatnonzero(races).tolist():
        rows = slice(int(world.inputs.offsets[race]), int(world.inputs.offsets[race + 1]))
        finish[rows] = int(world.inputs.sizes[race]) + 1 - finish[rows]
        odds[rows] = odds[rows][::-1]
    return replace(world, finish=finish, final_odds=odds).labels(2015)


def test_a_year_ignores_every_result_that_was_not_usable_before_it(
    world: StageWorld, result: WalkForwardResult
) -> None:
    years = world.inputs.years
    # The last races of a year are run on 28 December: their results are usable after the first
    # freeze of the next year, so neither the trees nor early stopping of 2014 may use them.
    last_day = np.array([name[4:8] == "1228" for name in world.inputs.race_ids])
    unknown = (years >= 2014) | (last_day & (years >= 2012))
    changed = predict_yearly(world.inputs, _reversed(world, unknown), SETTINGS)
    assert _year(changed, 2014).equals(_year(result, 2014))
    assert not _year(changed, 2015).equals(_year(result, 2015))


@pytest.mark.parametrize("year", [2010, 2012, 2013])
def test_a_usable_result_changes_the_prediction(
    world: StageWorld, result: WalkForwardResult, year: int
) -> None:
    changed = predict_yearly(world.inputs, _reversed(world, world.inputs.years == year), SETTINGS)
    before, after = _year(result, 2014), _year(changed, 2014)
    assert not after["log_win"].equals(before["log_win"])
    assert not after["p_win"].equals(before["p_win"])
    assert not after["third_score"].equals(before["third_score"])


def test_a_race_day_a_week_earlier_moves_the_label_boundary(
    world: StageWorld, result: WalkForwardResult
) -> None:
    # With labels usable before the first freeze, the late races do train the models.
    labels = world.labels(2015)
    early = replace(
        labels, label_usable_after=(datetime(2000, 1, 1, tzinfo=UTC),) * len(labels.race_ids)
    )
    changed = predict_yearly(world.inputs, early, SETTINGS)
    assert not _year(changed, 2014).equals(_year(result, 2014))
    late = [fold["winner"]["races_with_late_labels"] for fold in result.folds]  # type: ignore[index]
    assert late == [4, 4, 4, 4]
    assert changed.folds[0]["winner"]["races_with_late_labels"] == 0  # type: ignore[index]


def test_place_models_train_on_predictions_that_never_saw_the_race(
    world: StageWorld, result: WalkForwardResult
) -> None:
    histories: list[WinnerOutputs] = []
    winners: list[WinnerModel] = []
    places: list[PlaceModels] = []

    def record_winner(*arguments: object) -> WinnerModel:
        winners.append(fit_winner(*arguments))  # type: ignore[arg-type]
        return winners[-1]

    def record_places(
        inputs: StageInputs, labels: StageLabels, winner: WinnerOutputs, *rest: object
    ) -> PlaceModels:
        copies = (winner.log_market_share, winner.log_win, winner.final_win_odds)
        histories.append(WinnerOutputs(*(values.copy() for values in copies)))
        places.append(fit_places(inputs, labels, winner, *rest))  # type: ignore[arg-type]
        return places[-1]

    with (
        patch.object(stage_walk_forward, "fit_winner", record_winner),
        patch.object(stage_walk_forward, "fit_places", record_places),
    ):
        run = predict_yearly(world.inputs, world.labels(2015), SETTINGS)

    # Every earlier year keeps the prediction that was published for it: the one of a model
    # that stopped two years before. A model of the later year would have seen those races.
    row_years = np.repeat(world.inputs.years, world.inputs.sizes)
    published = run.predictions
    published_years = published["test_year"].to_numpy()
    for year, history in zip((2014, 2015), histories, strict=True):
        past = (row_years >= 2012) & (row_years < year)
        for values, name in (
            (history.log_win, "log_win"),
            (history.final_win_odds, "predicted_final_win_odds"),
        ):
            np.testing.assert_array_equal(
                values[past], published[name].to_numpy()[published_years < year]
            )
            assert np.isnan(values[row_years < 2012]).all()

    # The saved constants are those of the fitted models, each under its own name.
    for fold, winner_model in zip(run.folds, winners, strict=True):
        saved = fold["winner"]
        assert isinstance(saved, dict)
        assert saved["market_exponent"] == winner_model.market_exponent
        assert saved["market_blend"] == list(winner_model.market_blend)
        assert saved["iterations"] == winner_model.winner.iterations
        assert fold["final_win_odds"] == {"iterations": winner_model.final_win_odds.iterations}
    for fold, place_models in zip(run.folds[2:], places, strict=True):
        saved = fold["stages"]
        assert isinstance(saved, dict)
        assert saved["win_blend"] == list(place_models.win_blend)
        assert saved["second_iterations"] == place_models.second.iterations
        assert saved["third_iterations"] == place_models.third.iterations
        names = ("second_exponent", "third_exponent")
        for name in (*names, *(f"market_{name}" for name in names)):
            assert saved[name] == getattr(place_models, name)


def test_the_same_inputs_give_the_same_predictions(
    world: StageWorld, result: WalkForwardResult
) -> None:
    again = predict_yearly(world.inputs, world.labels(2015), SETTINGS)
    assert again.predictions.equals(result.predictions)
    assert again.folds == result.folds


def test_the_winner_model_learns_what_the_market_misses(
    world: StageWorld, result: WalkForwardResult
) -> None:
    won = world.finish[np.repeat(world.inputs.years >= 2012, world.inputs.sizes)] == 1
    log_win = result.predictions["log_win"].to_numpy()
    market = result.predictions["log_market_share"].to_numpy()
    assert -log_win[won].mean() < -market[won].mean() - 0.1


def test_folds_describe_the_run_without_any_loss(result: WalkForwardResult) -> None:
    assert [fold["purchase_year"] for fold in result.folds] == [2012, 2013, 2014, 2015]
    split = {
        "train_races",
        "early_stopping_races",
        "races_with_late_labels",
        "last_label_usable_after",
    }
    assert [fold["stages"] is None for fold in result.folds] == [True, True, False, False]
    for fold in result.folds:
        assert set(fold) == {
            "purchase_year",
            "predicted_races",
            "first_freeze_at",
            "winner",
            "final_win_odds",
            "stages",
        }
        winner, stages = fold["winner"], fold["stages"]
        assert isinstance(winner, dict)
        assert set(winner) == {"market_exponent", "market_blend", "iterations", *split}
        assert winner["last_label_usable_after"] < str(fold["first_freeze_at"])
        if stages is not None:
            assert isinstance(stages, dict)
            assert set(stages) == {
                "win_blend",
                "second_exponent",
                "third_exponent",
                "market_second_exponent",
                "market_third_exponent",
                "second_iterations",
                "third_iterations",
                *split,
            }


def test_progress_reports_no_loss(world: StageWorld) -> None:
    lines: list[object] = []
    predict_yearly(world.inputs, world.labels(2015), SETTINGS, progress=lines.append)
    assert [set(line) for line in lines] == [  # type: ignore[call-overload]
        {"year", "races", "winner_iterations", "year_seconds"}
    ] * 4


def test_delayed_inputs_are_predicted_by_the_same_models(
    world: StageWorld, result: WalkForwardResult
) -> None:
    run = predict_yearly(world.inputs, world.labels(2015), SETTINGS, delayed=world.inputs)
    assert run.predictions.equals(result.predictions)
    assert run.delayed is not None
    assert run.delayed.equals(result.predictions)

    features = world.inputs.features.copy()
    features[:, world.inputs.feature_names.index("m5_lq")] *= 0.5
    older = replace(world.inputs, features=features)
    changed = predict_yearly(world.inputs, world.labels(2015), SETTINGS, delayed=older)
    assert changed.predictions.equals(result.predictions)
    assert changed.delayed is not None
    assert not changed.delayed["log_win"].equals(result.predictions["log_win"])


def test_delayed_inputs_that_do_not_fit_are_rejected_before_training(world: StageWorld) -> None:
    order = list(range(len(world.inputs.feature_names)))[::-1]
    reordered = replace(
        world.inputs,
        features=world.inputs.features[:, order].copy(),
        feature_names=world.inputs.feature_names[::-1],
    )
    shorter = stage_world(range(2010, 2015), races_per_year=20).inputs
    with patch.object(stage_walk_forward, "fit_winner", side_effect=AssertionError("trained")):
        with pytest.raises(ValueError, match="must have the columns of the inputs"):
            predict_yearly(world.inputs, world.labels(2015), SETTINGS, delayed=reordered)
        with pytest.raises(ValueError, match="every predicted year"):
            predict_yearly(world.inputs, world.labels(2015), SETTINGS, delayed=shorter)


def test_labels_of_the_last_year_are_not_accepted(world: StageWorld) -> None:
    for labels in (world.labels(), world.labels(2014)):
        with pytest.raises(ValueError, match="exactly the races before the last year"):
            predict_yearly(world.inputs, labels, SETTINGS)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"winner_first_year": 2011}, "winner_train_start_year"),
        ({"stage_first_year": 2013}, r"winner_first_year \+ 2"),
        ({"last_year": 2013}, "must not be earlier"),
    ],
)
def test_years_without_training_or_early_stopping_are_rejected(
    change: dict[str, int], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        replace(SETTINGS, **change)  # type: ignore[arg-type]
