"""Tests for the stage models' inputs, offsets and pair orientation, with stub boosters."""

from collections.abc import Callable
from dataclasses import replace
from unittest.mock import patch

import numpy as np
import pytest

from models.backends.lightgbm_stages import ChoiceRows, StageBooster, TreeSettings
from models.dataset.stage_arrays import WinnerOutputs, offsets_of_sizes, rows_of_races
from models.experiments import stage_models
from models.experiments.stage_models import (
    PlaceModels,
    StageTreeSettings,
    WinnerModel,
    fit_places,
    fit_winner,
    predict_places,
    predict_winner,
    winner_context,
)
from models.probability.conditional_logit import fit_conditional_logit, race_log_softmax
from tests.stage_fixtures import FEATURES, StageWorld, stage_world, with_features

# Four different settings, so that a stage trained with another stage's trees is noticed.
TREES = StageTreeSettings(*(TreeSettings({"seed": seed}, 1, 1) for seed in range(4)))


class _Stub:
    """Predict with a plain function of the feature rows."""

    best_iteration = 1

    def __init__(self, function: Callable[[np.ndarray], np.ndarray]) -> None:
        self.function = function
        self.seen: list[np.ndarray] = []

    def predict(self, data: object, *, num_iteration: int | None = None) -> object:
        assert isinstance(data, np.ndarray)
        assert num_iteration == 1
        self.seen.append(data)
        return self.function(data)


def _booster(function: Callable[[np.ndarray], np.ndarray]) -> StageBooster:
    return StageBooster(_Stub(function), 1)


def _zero(rows: np.ndarray) -> np.ndarray:
    return np.zeros(len(rows))


@pytest.fixture
def world() -> StageWorld:
    return stage_world([2010, 2011], races_per_year=40, sizes=(8, 5, 9))


def _winner_outputs(world: StageWorld) -> WinnerOutputs:
    share, signal, noise = (world.inputs.column(name) for name in ("m5_lq", "signal", "noise"))
    odds = world.inputs.column("m5_o") * np.exp(0.1 * noise)
    return WinnerOutputs(share, race_log_softmax(share + 0.1 * signal, world.inputs.offsets), odds)


def test_the_winner_context_compares_the_winner_with_the_candidate() -> None:
    winner = np.array([[0.5, 0.25, -1.0, 2.0]], dtype=np.float32)
    candidate = np.array([[0.25, 1.0, -3.0, 0.5]], dtype=np.float32)
    context = winner_context(winner, candidate)

    assert context.dtype == np.float32
    np.testing.assert_array_equal(
        context, [[0.5, 0.25, -1.0, 2.0, -0.25, 0.125, 0.75, -0.125, 1.0]]
    )


def test_winner_predictions_follow_the_fitted_constants(world: StageWorld) -> None:
    signal = world.inputs.feature_names.index("signal")
    model = WinnerModel(
        0.9,
        (1.2, -0.3),
        _booster(lambda x: x[:, signal].astype(float)),
        _booster(lambda x: 0 * x[:, 0] + 0.5),
        FEATURES,
    )
    races = np.array([3, 1])
    outputs = predict_winner(world.inputs, races, model)

    rows = rows_of_races(world.inputs.offsets, races)
    share = world.inputs.column("m5_lq")[rows]
    raw = 1.2 * (0.9 * share + world.inputs.column("signal")[rows]) - 0.3 * share
    first = int(world.inputs.sizes[3])
    for part in (slice(0, first), slice(first, None)):
        expected = np.exp(raw[part]) / np.exp(raw[part]).sum()
        np.testing.assert_allclose(np.exp(outputs.log_win[part]), expected)
    np.testing.assert_allclose(
        outputs.final_win_odds, world.inputs.column("m5_o")[rows] * np.exp(0.5)
    )


def test_second_scores_put_the_winner_in_the_row(world: StageWorld) -> None:
    width = len(world.inputs.feature_names)
    # Reads the winner's gate (context column 1) and the candidate's own gate.
    gate = world.inputs.feature_names.index("ug")
    second = _booster(lambda x: 10.0 * x[:, width + 1] + x[:, gate])
    model = PlaceModels((1.0, 0.0, 0.0), 0.8, 0.7, 0.9, 0.6, second, _booster(_zero), FEATURES)
    races = np.array([2, 0])
    rows = rows_of_races(world.inputs.offsets, races)
    everything = _winner_outputs(world)
    winner = WinnerOutputs(
        everything.log_market_share[rows], everything.log_win[rows], everything.final_win_odds[rows]
    )
    outputs = predict_places(world.inputs, races, winner, model)

    size = int(world.inputs.sizes[2])
    gates = world.inputs.column("ug")[rows][:size]
    matrix = outputs.second_scores[0]
    assert [len(part) for part in outputs.second_scores] == world.inputs.sizes[races].tolist()
    expected = 10 * gates[:, None] + gates[None, :] + 0.8 * winner.log_win[:size][None, :]
    off_diagonal = ~np.eye(size, dtype=np.bool_)
    np.testing.assert_allclose(matrix[off_diagonal], expected[off_diagonal], rtol=1e-5)
    assert np.isnan(np.diag(matrix)).all()
    np.testing.assert_allclose(outputs.third_scores, 0.7 * winner.log_win)
    np.testing.assert_allclose(outputs.win[:size].sum(), 1)


def test_pairs_are_predicted_the_same_in_small_chunks(world: StageWorld) -> None:
    second = _booster(lambda x: x.sum(axis=1).astype(float))
    model = PlaceModels((1.0, 0.0, 0.0), 0.8, 0.7, 0.9, 0.6, second, _booster(_zero), FEATURES)
    races = np.arange(5)
    rows = rows_of_races(world.inputs.offsets, races)
    names = ["early_rel", "kal_l3~"]
    filled = world.inputs.features.copy()
    for name in names:
        column = world.inputs.feature_names.index(name)
        filled[:, column] = np.nan_to_num(filled[:, column])
    world = with_features(world, filled)
    everything = _winner_outputs(world)
    winner = WinnerOutputs(
        everything.log_market_share[rows], everything.log_win[rows], everything.final_win_odds[rows]
    )
    whole = predict_places(world.inputs, races, winner, model)
    with patch.object(stage_models, "_PAIR_CHUNK", 7):
        parts = predict_places(world.inputs, races, winner, model)
    for left, right in zip(whole.second_scores, parts.second_scores, strict=True):
        np.testing.assert_array_equal(left, right)


def test_place_training_leaves_out_the_better_places_and_small_fields(world: StageWorld) -> None:
    labels = world.labels()
    winner = _winner_outputs(world)
    calls: list[tuple[ChoiceRows, ChoiceRows, TreeSettings]] = []

    def fit(train: ChoiceRows, valid: ChoiceRows, settings: TreeSettings) -> StageBooster:
        calls.append((train, valid, settings))
        return _booster(_zero)

    train, valid = np.arange(40), np.arange(40, 80)
    with patch.object(stage_models, "fit_choice_booster", fit):
        model = fit_places(world.inputs, labels, winner, train, valid, TREES)

    assert [settings for *_, settings in calls] == [TREES.second, TREES.third]
    for split, first_race in ((0, 0), (1, 40)):
        second, third = (call[split] for call in calls)
        assert isinstance(second, ChoiceRows)
        assert isinstance(third, ChoiceRows)
        large = [
            race for race in range(first_race, first_race + 40) if world.inputs.sizes[race] >= 8
        ]
        assert np.diff(second.offsets).tolist() == [world.inputs.sizes[race] - 1 for race in large]
        assert np.diff(third.offsets).tolist() == [world.inputs.sizes[race] - 2 for race in large]

        rows = rows_of_races(world.inputs.offsets, large)
        finish = labels.finish_positions[rows]
        for part, place, exponent in (
            (second, 2, model.second_exponent),
            (third, 3, model.third_exponent),
        ):
            left = finish >= place
            np.testing.assert_array_equal(part.chosen, finish[left] == place)
            np.testing.assert_allclose(part.base_scores, exponent * winner.log_win[rows][left])
            np.testing.assert_array_equal(
                part.features[:, : len(world.inputs.feature_names)],
                world.inputs.features[rows][left],
            )


def test_place_training_skips_the_races_that_have_no_clear_result(world: StageWorld) -> None:
    offsets = world.inputs.offsets
    # Race 0 has a runner without final odds and race 2 two horses tied for second.
    world.final_odds[int(offsets[0])] = np.nan
    third = int(offsets[2]) + world.finish[offsets[2] : offsets[3]].tolist().index(3)
    world.finish[third] = 2
    winner = _winner_outputs(world)
    seen: list[ChoiceRows] = []

    def fit(train: ChoiceRows, valid: ChoiceRows, settings: TreeSettings) -> StageBooster:
        seen.append(train)
        return _booster(_zero)

    with patch.object(stage_models, "fit_choice_booster", fit):
        model = fit_places(
            world.inputs, world.labels(), winner, np.arange(40), np.arange(40, 80), TREES
        )

    kept = [race for race in range(40) if world.inputs.sizes[race] >= 8 and race not in (0, 2)]
    for place, part in zip((2, 3), seen, strict=True):
        assert np.diff(part.offsets).tolist() == [
            world.inputs.sizes[race] - place + 1 for race in kept
        ]
    assert (model.second_exponent,) == pytest.approx(
        _fitted_by_hand(world, kept, 2, [winner.log_win])
    )
    # A tie for second leaves the winner clear, so only race 0 leaves the win blend.
    columns = [winner.log_win, winner.log_market_share, -np.log(winner.final_win_odds)]
    assert model.win_blend == pytest.approx(_fitted_by_hand(world, list(range(1, 80)), 1, columns))


def test_misaligned_inputs_are_rejected(world: StageWorld) -> None:
    winner, races = _winner_outputs(world), np.array([0])
    shorter = WinnerOutputs(
        winner.log_market_share[8:], winner.log_win[8:], winner.final_win_odds[8:]
    )
    with pytest.raises(ValueError, match="must cover exactly"):
        fit_places(world.inputs, world.labels(), shorter, np.arange(40), np.arange(40, 80), TREES)
    places = PlaceModels(
        (1.0, 0.0, 0.0), 1.0, 1.0, 1.0, 1.0, _booster(_zero), _booster(_zero), FEATURES
    )
    with pytest.raises(ValueError, match="must cover exactly 8 rows"):
        predict_places(world.inputs, races, winner, places)

    order = [1, 0, *range(2, len(FEATURES))]
    swapped = replace(
        world.inputs,
        features=world.inputs.features[:, order].copy(),
        feature_names=tuple(FEATURES[index] for index in order),
    )
    own = WinnerOutputs(winner.log_market_share[:8], winner.log_win[:8], winner.final_win_odds[:8])
    model = WinnerModel(1.0, (1.0, 0.0), _booster(_zero), _booster(_zero), FEATURES)
    with pytest.raises(ValueError, match="must have the columns of the training"):
        predict_winner(swapped, races, model)
    with pytest.raises(ValueError, match="must have the columns of the training"):
        predict_places(swapped, races, own, places)


def test_training_and_prediction_describe_a_pair_in_the_same_way(world: StageWorld) -> None:
    labels, winner = world.labels(), _winner_outputs(world)
    trained: list[ChoiceRows] = []

    def fit(train: ChoiceRows, valid: ChoiceRows, settings: TreeSettings) -> StageBooster:
        trained.append(train)
        return _booster(_zero)

    race = 2
    with patch.object(stage_models, "fit_choice_booster", fit):
        fit_places(world.inputs, labels, winner, np.arange(40), np.arange(40, 80), TREES)
    stub = _Stub(_zero)
    model = PlaceModels(
        (1.0, 0.0, 0.0), 1.0, 1.0, 1.0, 1.0, StageBooster(stub, 1), _booster(_zero), FEATURES
    )
    rows = rows_of_races(world.inputs.offsets, [race])
    own = WinnerOutputs(
        winner.log_market_share[rows], winner.log_win[rows], winner.final_win_odds[rows]
    )
    predict_places(world.inputs, np.array([race]), own, model)

    size = int(world.inputs.sizes[race])
    first = labels.finish_positions[rows].tolist().index(1)
    # Predicted pairs run winner by winner and leave out the winner itself.
    predicted = stub.seen[0][first * (size - 1) : (first + 1) * (size - 1)]
    position = [large for large in range(40) if world.inputs.sizes[large] >= 8].index(race)
    start, stop = trained[0].offsets[position : position + 2]
    np.testing.assert_array_equal(trained[0].features[start:stop], predicted)


def _fitted_by_hand(
    world: StageWorld, races: list[int], place: int, columns: list[np.ndarray]
) -> tuple[float, ...]:
    """Fit a conditional logit on the horses left for a place, collected race by race."""
    features, chosen, sizes = [], [], []
    for race in races:
        rows = range(int(world.inputs.offsets[race]), int(world.inputs.offsets[race + 1]))
        left = [row for row in rows if world.finish[row] >= place]
        features.extend([[column[row] for column in columns] for row in left])
        chosen.extend([bool(world.finish[row] == place) for row in left])
        sizes.append(len(left))
    return fit_conditional_logit(
        np.array(features), np.array(chosen), offsets_of_sizes(np.array(sizes))
    )


def test_place_constants_come_from_the_documented_races_and_strengths(world: StageWorld) -> None:
    winner = _winner_outputs(world)
    train, valid = np.arange(40), np.arange(40, 80)
    with patch.object(stage_models, "fit_choice_booster", lambda *_: _booster(_zero)):
        model = fit_places(world.inputs, world.labels(), winner, train, valid, TREES)

    large = [race for race in range(80) if world.inputs.sizes[race] >= 8]
    early = [race for race in large if race < 40]
    for place, own, market in (
        (2, model.second_exponent, model.market_second_exponent),
        (3, model.third_exponent, model.market_third_exponent),
    ):
        assert (own,) == pytest.approx(_fitted_by_hand(world, early, place, [winner.log_win]))
        assert (market,) == pytest.approx(
            _fitted_by_hand(world, large, place, [winner.log_market_share])
        )
    # The blend uses fields of any size and both splits.
    final_share = -np.log(winner.final_win_odds)
    columns = [winner.log_win, winner.log_market_share, final_share]
    assert model.win_blend == pytest.approx(_fitted_by_hand(world, list(range(80)), 1, columns))


def test_missing_context_counts_as_zero(world: StageWorld) -> None:
    changed = world.inputs.features.copy()
    for name in ("early_rel", "ug", "kal_l3~"):
        changed[:, world.inputs.feature_names.index(name)] = np.nan
    world = with_features(world, changed)
    stub = _Stub(_zero)
    model = PlaceModels(
        (1.0, 0.0, 0.0), 1.0, 1.0, 1.0, 1.0, StageBooster(stub, 1), _booster(_zero), FEATURES
    )
    rows = rows_of_races(world.inputs.offsets, [0])
    everything = _winner_outputs(world)
    winner = WinnerOutputs(
        everything.log_market_share[rows], everything.log_win[rows], everything.final_win_odds[rows]
    )
    predict_places(world.inputs, np.array([0]), winner, model)
    context = stub.seen[0][:, len(world.inputs.feature_names) :]
    np.testing.assert_array_equal(np.delete(context, [2, 7], axis=1), 0)
    np.testing.assert_array_equal(context[:, 7], 0.25)


def test_winner_training_starts_from_the_market_and_skips_excluded_races(world: StageWorld) -> None:
    world.final_odds[int(world.inputs.offsets[4])] = np.nan
    labels = world.labels()
    choices: list[tuple[ChoiceRows, ChoiceRows, TreeSettings]] = []
    regressions: list[tuple[object, ...]] = []

    def fit(train: ChoiceRows, valid: ChoiceRows, settings: TreeSettings) -> StageBooster:
        choices.append((train, valid, settings))
        signal = world.inputs.feature_names.index("signal")
        return _booster(lambda x: x[:, signal].astype(float))

    def regress(*arguments: object) -> StageBooster:
        regressions.append(arguments)
        return _booster(_zero)

    with (
        patch.object(stage_models, "fit_choice_booster", fit),
        patch.object(stage_models, "fit_regression_booster", regress),
    ):
        model = fit_winner(world.inputs, labels, np.arange(40), np.arange(40, 80), TREES)

    ((*splits, settings),), ((*tables, odds_settings),) = choices, regressions
    assert (settings, odds_settings) == (TREES.winner, TREES.final_win_odds)
    kept = [race for race in range(40) if race != 4]
    for split, races, features, target in (
        (splits[0], kept, tables[0], tables[1]),
        (splits[1], list(range(40, 80)), tables[2], tables[3]),
    ):
        assert isinstance(split, ChoiceRows)
        rows = rows_of_races(world.inputs.offsets, races)
        share = world.inputs.column("m5_lq")[rows]
        np.testing.assert_array_equal(np.diff(split.offsets), world.inputs.sizes[races])
        np.testing.assert_allclose(split.base_scores, model.market_exponent * share)
        np.testing.assert_array_equal(split.chosen, labels.finish_positions[rows] == 1)
        for table in (split.features, features):
            np.testing.assert_array_equal(table, world.inputs.features[rows])
        np.testing.assert_allclose(
            np.asarray(target), np.log(world.final_odds[rows] / world.inputs.column("m5_o")[rows])
        )
    # The market blend belongs to the early-stopping year.
    everything = world.inputs.column("m5_lq")
    score = model.market_exponent * everything + world.inputs.column("signal")
    assert model.market_blend == pytest.approx(
        _fitted_by_hand(world, list(range(40, 80)), 1, [score, everything])
    )
