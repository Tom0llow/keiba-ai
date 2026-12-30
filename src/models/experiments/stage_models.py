"""Fit and apply the first, second and third place models of one purchase year (ADR-062).

The winner model starts from the five-minute win market. The second-place model knows who
won; the third-place model leaves out the first two and does not know their order. The
place models start from win probabilities that never saw the race. Prediction functions
take no result.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

import numpy as np

from models.backends.lightgbm_stages import (
    ChoiceRows,
    StageBooster,
    TreeSettings,
    fit_choice_booster,
    fit_regression_booster,
)
from models.dataset.stage_arrays import (
    BoolArray,
    Float32Array,
    FloatArray,
    IntArray,
    PlaceOutputs,
    StageInputs,
    StageLabels,
    WinnerOutputs,
    offsets_of_sizes,
    rows_of_races,
)
from models.probability.conditional_logit import (
    fit_conditional_logit,
    race_log_softmax,
    race_softmax,
)

MARKET_SHARE_COLUMN: Final = "m5_lq"
WIN_ODDS_COLUMN: Final = "m5_o"
# The columns the second-place model compares between the winner and each candidate.
POSITION_COLUMN: Final = "early_rel"
GATE_COLUMN: Final = "ug"
CLOSING_COLUMN: Final = "kal_l3~"
# What ``winner_context`` adds to the stage columns of a candidate for second place.
WINNER_CONTEXT_COLUMNS: Final = 9
_PAIR_CHUNK = 150_000


@dataclass(frozen=True)
class StageTreeSettings:
    """Hold the booster settings of every stage."""

    winner: TreeSettings
    final_win_odds: TreeSettings
    second: TreeSettings
    third: TreeSettings


@dataclass(frozen=True)
class WinnerModel:
    """Hold the winner and final win odds models of one purchase year.

    ``market_exponent`` scales the log market share the trees start from. ``market_blend``
    combines that score and the log share on the early-stopping year. Trees read columns by
    position, so ``feature_names`` keeps the order they were trained with.
    """

    market_exponent: float
    market_blend: tuple[float, float]
    winner: StageBooster
    final_win_odds: StageBooster
    feature_names: tuple[str, ...]


@dataclass(frozen=True)
class PlaceModels:
    """Hold the win blend and the second and third place models of one purchase year.

    ``win_blend`` weighs the log win probability, the log market share and the log share
    of the predicted final odds. The market exponents shrink the market's own strengths
    for second and third place; they are a baseline here and an input of PR 3.
    """

    win_blend: tuple[float, float, float]
    second_exponent: float
    third_exponent: float
    market_second_exponent: float
    market_third_exponent: float
    second: StageBooster
    third: StageBooster
    feature_names: tuple[str, ...]


def fit_winner(
    inputs: StageInputs,
    labels: StageLabels,
    train_races: IntArray,
    valid_races: IntArray,
    settings: StageTreeSettings,
) -> WinnerModel:
    """Fit the winner and final win odds models on the usable races of the two splits."""
    usable = labels.winner_races
    train, valid = (
        _WinnerRows(inputs, labels, races[usable[races]]) for races in (train_races, valid_races)
    )
    (exponent,) = fit_conditional_logit(train.log_share[:, None], train.won, train.offsets)
    winner = fit_choice_booster(
        ChoiceRows(train.features, exponent * train.log_share, train.won, train.offsets),
        ChoiceRows(valid.features, exponent * valid.log_share, valid.won, valid.offsets),
        settings.winner,
    )
    score = exponent * valid.log_share + winner.predict(valid.features)
    blend = fit_conditional_logit(
        np.stack((score, valid.log_share), axis=1), valid.won, valid.offsets
    )
    final_win_odds = fit_regression_booster(
        train.features,
        train.log_odds_change,
        valid.features,
        valid.log_odds_change,
        settings.final_win_odds,
    )
    return WinnerModel(exponent, (blend[0], blend[1]), winner, final_win_odds, inputs.feature_names)


def predict_winner(inputs: StageInputs, races: IntArray, model: WinnerModel) -> WinnerOutputs:
    """Predict the given races, in their row order.

    Raises:
        ValueError: If the columns differ from those of the training.
    """
    _require_columns(inputs, model.feature_names)
    rows = rows_of_races(inputs.offsets, races)
    offsets = offsets_of_sizes(inputs.sizes[races])
    features = inputs.features[rows]
    share, odds = (inputs.column(name)[rows] for name in (MARKET_SHARE_COLUMN, WIN_ODDS_COLUMN))
    score = model.market_exponent * share + model.winner.predict(features)
    blended = model.market_blend[0] * score + model.market_blend[1] * share
    return WinnerOutputs(
        log_market_share=share,
        log_win=race_log_softmax(blended, offsets),
        final_win_odds=odds * np.exp(model.final_win_odds.predict(features)),
    )


def fit_places(
    inputs: StageInputs,
    labels: StageLabels,
    winner: WinnerOutputs,
    train_races: IntArray,
    valid_races: IntArray,
    settings: StageTreeSettings,
) -> PlaceModels:
    """Fit the win blend and the place models on out-of-sample win predictions.

    ``winner`` covers every row of ``inputs``. The rows of a race must come from a winner
    model that was trained without that race.

    Raises:
        ValueError: If ``winner`` has another number of rows than ``inputs``.
    """
    _require_rows(winner, len(inputs.horse_ids))
    past = np.concatenate((train_races, valid_races))
    blended = past[labels.winner_races[past]]
    rows = rows_of_races(inputs.offsets, blended)
    win_blend = fit_conditional_logit(
        _blend_features(winner, rows, offsets_of_sizes(inputs.sizes[blended])),
        labels.finish_positions[rows] == 1,
        offsets_of_sizes(inputs.sizes[blended]),
    )
    train, valid = (races[labels.stage_races[races]] for races in (train_races, valid_races))
    both = np.concatenate((train, valid))
    exponents: dict[int, float] = {}
    market: dict[int, float] = {}
    boosters: dict[int, StageBooster] = {}
    for place, trees in ((2, settings.second), (3, settings.third)):
        exponents[place] = _strength_exponent(labels, winner.log_win, train, place)
        market[place] = _strength_exponent(labels, winner.log_market_share, both, place)
        boosters[place] = fit_choice_booster(
            _place_rows(inputs, labels, winner, train, place, exponents[place]),
            _place_rows(inputs, labels, winner, valid, place, exponents[place]),
            trees,
        )
    return PlaceModels(
        win_blend=(win_blend[0], win_blend[1], win_blend[2]),
        second_exponent=exponents[2],
        third_exponent=exponents[3],
        market_second_exponent=market[2],
        market_third_exponent=market[3],
        second=boosters[2],
        third=boosters[3],
        feature_names=inputs.feature_names,
    )


def predict_places(
    inputs: StageInputs, races: IntArray, winner: WinnerOutputs, model: PlaceModels
) -> PlaceOutputs:
    """Predict the given races; ``winner`` holds their rows only, in the same order.

    Raises:
        ValueError: If the columns differ from those of the training, or ``winner`` has
            another number of rows than the races.
    """
    _require_columns(inputs, model.feature_names)
    rows = rows_of_races(inputs.offsets, races)
    _require_rows(winner, len(rows))
    sizes = inputs.sizes[races]
    offsets = offsets_of_sizes(sizes)
    features = inputs.features[rows]
    blend = _blend_features(winner, np.arange(len(rows)), offsets)
    return PlaceOutputs(
        win=race_softmax(blend @ np.array(model.win_blend), offsets),
        third_scores=model.third_exponent * winner.log_win + model.third.predict(features),
        second_scores=_second_scores(inputs, rows, features, winner.log_win, sizes, model),
    )


def _second_scores(
    inputs: StageInputs,
    rows: IntArray,
    features: Float32Array,
    log_win: FloatArray,
    sizes: IntArray,
    model: PlaceModels,
) -> tuple[Float32Array, ...]:
    """Score every ordered pair (winner, candidate) of each race."""
    starts = offsets_of_sizes(sizes)
    winner, candidate = (
        np.concatenate([start + part for start, part in zip(starts, parts, strict=False)])
        for parts in (
            [np.repeat(np.arange(size), size) for size in sizes.tolist()],
            [np.tile(np.arange(size), size) for size in sizes.tolist()],
        )
    )
    context = _context_columns(inputs, rows, log_win)
    scores = np.full(len(winner), np.nan, dtype=np.float32)
    distinct = np.flatnonzero(winner != candidate)
    for begin in range(0, len(distinct), _PAIR_CHUNK):
        pairs = distinct[begin : begin + _PAIR_CHUNK]
        first, second = winner[pairs], candidate[pairs]
        table = np.concatenate(
            (features[second], winner_context(context[first], context[second])), axis=1
        )
        scores[pairs] = model.second_exponent * log_win[second] + model.second.predict(table)
    ends = offsets_of_sizes(sizes**2)
    return tuple(
        scores[ends[race] : ends[race + 1]].reshape(size, size)
        for race, size in enumerate(sizes.tolist())
    )


def winner_context(winner: Float32Array, candidate: Float32Array) -> Float32Array:
    """Describe a candidate for second place against the winner, in nine columns.

    Both arguments hold position, gate, log win probability and closing speed. The column
    order is part of the model: LightGBM samples columns by position.
    """
    position, gate, _, closing = candidate.T
    first_position, first_gate, first_log_win, first_closing = winner.T
    return np.stack(
        (
            first_position,
            first_gate,
            first_log_win,
            first_closing,
            position - first_position,
            position * first_position,
            np.abs(gate - first_gate),
            (gate - np.float32(0.5)) * (first_gate - np.float32(0.5)),
            closing * first_closing,
        ),
        axis=1,
    )


def _context_columns(inputs: StageInputs, rows: IntArray, log_win: FloatArray) -> Float32Array:
    """Return position, gate, log win probability and closing speed; missing ones are zero."""
    position, gate, closing = (
        np.nan_to_num(inputs.features[rows, inputs.feature_names.index(name)])
        for name in (POSITION_COLUMN, GATE_COLUMN, CLOSING_COLUMN)
    )
    return np.stack((position, gate, log_win.astype(np.float32), closing), axis=1)


def _place_rows(
    inputs: StageInputs,
    labels: StageLabels,
    winner: WinnerOutputs,
    races: IntArray,
    place: int,
    exponent: float,
) -> ChoiceRows:
    """Return the runners behind the first ``place - 1``, one of which takes the place."""
    rows = rows_of_races(inputs.offsets, races)
    finish = labels.finish_positions[rows]
    behind, offsets = _runners_behind(finish, inputs.sizes[races], place)
    kept = rows[behind]
    features = inputs.features[kept]
    if place == 2:
        context = _context_columns(inputs, rows, winner.log_win[rows])
        of_winner = np.repeat(context[finish == 1], inputs.sizes[races], axis=0)
        features = np.concatenate(
            (features, winner_context(of_winner[behind], context[behind])), axis=1
        )
    return ChoiceRows(features, exponent * winner.log_win[kept], finish[behind] == place, offsets)


def _strength_exponent(
    labels: StageLabels, log_strength: FloatArray, races: IntArray, place: int
) -> float:
    """Fit the power of a win strength that best explains one lower place."""
    rows = rows_of_races(labels.offsets, races)
    finish = labels.finish_positions[rows]
    behind, offsets = _runners_behind(finish, np.diff(labels.offsets)[races], place)
    (exponent,) = fit_conditional_logit(
        log_strength[rows][behind][:, None], finish[behind] == place, offsets
    )
    return exponent


def _runners_behind(finish: IntArray, sizes: IntArray, place: int) -> tuple[BoolArray, IntArray]:
    """Mark the rows left once the better places are taken, and return their race offsets."""
    behind = ~((finish >= 1) & (finish < place))
    return behind, offsets_of_sizes(sizes - (place - 1))


def _blend_features(winner: WinnerOutputs, rows: IntArray, offsets: IntArray) -> FloatArray:
    """Stack the log win probability, log market share and log predicted final share."""
    final_share = race_log_softmax(-np.log(winner.final_win_odds[rows]), offsets)
    return np.stack((winner.log_win[rows], winner.log_market_share[rows], final_share), axis=1)


def _require_columns(inputs: StageInputs, feature_names: tuple[str, ...]) -> None:
    if inputs.feature_names != feature_names:
        raise ValueError("stage inputs must have the columns of the training, in their order")


def _require_rows(winner: WinnerOutputs, rows: int) -> None:
    if any(
        len(values) != rows
        for values in (winner.log_market_share, winner.log_win, winner.final_win_odds)
    ):
        raise ValueError(f"win predictions must cover exactly {rows} rows")


class _WinnerRows:
    """Collect the training rows of the winner stage for one split."""

    def __init__(self, inputs: StageInputs, labels: StageLabels, races: IntArray) -> None:
        rows = rows_of_races(inputs.offsets, races)
        self.offsets = offsets_of_sizes(inputs.sizes[races])
        self.features = inputs.features[rows]
        self.log_share = inputs.column(MARKET_SHARE_COLUMN)[rows]
        self.won = labels.finish_positions[rows] == 1
        self.log_odds_change = np.log(
            labels.final_win_odds[rows] / inputs.column(WIN_ODDS_COLUMN)[rows]
        )


__all__ = [
    "WINNER_CONTEXT_COLUMNS",
    "PlaceModels",
    "StageTreeSettings",
    "WinnerModel",
    "fit_places",
    "fit_winner",
    "predict_places",
    "predict_winner",
    "winner_context",
]
