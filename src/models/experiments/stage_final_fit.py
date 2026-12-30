"""Fit every model of one purchase year from saved out-of-sample predictions (ADR-068).

``predict_yearly`` and ``predict_combination_odds_yearly`` train year after year and keep no
trees. Their saved predictions are all that the last year needs from the earlier ones, so
this module fits that year alone, with the same functions, races and samples.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import cast

import numpy as np

from models.backends.lightgbm_stages import (
    StageBooster,
    booster_features,
    columns_without_missing_branch,
)
from models.dataset.combination_arrays import CombinationOutcomes, Pool
from models.dataset.stage_arrays import (
    IntArray,
    StageInputs,
    StageLabels,
    WinnerOutputs,
)
from models.evaluation.yearly_folds import YearlyFoldPlan, plan_upcoming_year
from models.experiments.combination_odds import (
    OddsModel,
    pool_list,
    pool_rows,
    pool_stage_columns,
    stage_orders,
)
from models.experiments.combination_odds_walk_forward import (
    CombinationOddsSettings,
    PredictedTrios,
    fit_year_blend,
    fit_year_models,
)
from models.experiments.odds_source import OddsSource, expected_trio_payouts
from models.experiments.stage_models import (
    WINNER_CONTEXT_COLUMNS,
    PlaceModels,
    StageTreeSettings,
    WinnerModel,
    fit_places,
    fit_winner,
)
from models.experiments.stage_walk_forward import StageCalendar
from models.probability.trio_market_blend import TrioMarketBlend


@dataclass(frozen=True)
class StageModelSet:
    """Hold everything that predicts the races of one purchase year.

    ``required_columns`` names the stage columns on which some tree would read a missing
    value as zero, without an error, because its training rows never missed one (ADR-038).
    ``label_usable_through`` is the latest time at which a used result became usable.
    """

    purchase_year: int
    winner: WinnerModel
    places: PlaceModels
    odds: Mapping[Pool, OddsModel]
    trio_blend: TrioMarketBlend
    required_columns: tuple[str, ...]
    label_usable_through: datetime


def fit_final_models(
    inputs: StageInputs,
    labels: StageLabels,
    source: OddsSource,
    outcomes: CombinationOutcomes,
    trees: StageTreeSettings,
    odds_settings: CombinationOddsSettings,
    *,
    purchase_year: int,
    first_freeze_at: datetime,
) -> StageModelSet:
    """Fit the stage models, the combination odds and the trio blend of one purchase year.

    Args:
        inputs: The features of every race from the first training year to the year before
            the purchase year.
        labels: The results of the same races.
        source: The saved predictions of the years that have some, up to the same year, with
            the columns of the combination odds.
        outcomes: The final odds and payouts of the races of ``source``.
        trees: The booster settings that made the stage predictions.
        odds_settings: The settings that made the combination odds.
        purchase_year: The year to predict.
        first_freeze_at: Its first freeze; later results stay unused.

    Raises:
        ValueError: If the sides cover other races, or the predictions do not reach the year
            before the purchase year.
    """
    if labels.race_ids != inputs.race_ids or outcomes.race_ids != source.inputs.stage.race_ids:
        raise ValueError("results must cover exactly the races of the inputs")
    history, first_predicted = _history(inputs, source)
    if int(inputs.years[-1]) != purchase_year - 1:
        raise ValueError("the inputs must end with the year before the purchase year")
    calendar = StageCalendar.of(inputs, labels.label_usable_after)
    winner_plan = plan_upcoming_year(
        calendar,
        train_start_year=int(inputs.years[0]),
        test_year=purchase_year,
        first_freeze_at=first_freeze_at,
    )
    place_plan = plan_upcoming_year(
        calendar,
        train_start_year=first_predicted,
        test_year=purchase_year,
        first_freeze_at=first_freeze_at,
    )
    winner = fit_winner(inputs, labels, *_races(winner_plan), trees)
    places = fit_places(inputs, labels, history, *_races(place_plan), trees)
    odds, blend = _fit_odds(source, labels, outcomes, odds_settings, purchase_year, first_freeze_at)
    return StageModelSet(
        purchase_year=purchase_year,
        winner=winner,
        places=places,
        odds=odds,
        trio_blend=blend,
        required_columns=find_required_columns(winner, places, odds),
        label_usable_through=max(
            winner_plan.audit.train_max_label_usable_after,
            winner_plan.audit.valid_max_label_usable_after,
        ),
    )


def find_required_columns(
    winner: WinnerModel, places: PlaceModels, odds: Mapping[Pool, OddsModel]
) -> tuple[str, ...]:
    """Return the stage columns, in their order, that some tree cannot read when missing.

    The boosters train on different years, so a column that is missing only in the early
    ones is safe for some of them and not for the others. The trees themselves tell.
    """
    columns = winner.feature_names
    sources: list[tuple[StageBooster, tuple[str | None, ...]]] = [
        (winner.winner, columns),
        (winner.final_win_odds, columns),
        # The columns after the stage columns describe the winner; none of them is missing.
        (places.second, (*columns, *(None,) * WINNER_CONTEXT_COLUMNS)),
        (places.third, columns),
        *((model.booster, pool_stage_columns(pool)) for pool, model in odds.items()),
    ]
    required: set[str] = set()
    for booster, names in sources:
        if booster_features(booster) != len(names):
            raise ValueError("a booster reads another number of columns than its inputs have")
        found = (names[column] for column in columns_without_missing_branch(booster))
        required.update(name for name in found if name is not None)
    return tuple(name for name in columns if name in required)


def _fit_odds(
    source: OddsSource,
    labels: StageLabels,
    outcomes: CombinationOutcomes,
    settings: CombinationOddsSettings,
    purchase_year: int,
    first_freeze_at: datetime,
) -> tuple[dict[Pool, OddsModel], TrioMarketBlend]:
    """Repeat the last step of ``predict_combination_odds_yearly`` on saved predictions."""
    stage = source.inputs.stage
    years = stage.years
    usable_after = labels.label_usable_after[-len(stage.race_ids) :]
    plan = plan_upcoming_year(
        StageCalendar.of(stage, usable_after),
        train_start_year=int(years[0]),
        test_year=purchase_year,
        first_freeze_at=first_freeze_at,
    )
    usable = np.zeros(len(years), dtype=np.bool_)
    usable[[*plan.train_races, *plan.valid_races]] = True
    first_used = settings.first_used_year(purchase_year, int(years[0]))
    models = fit_year_models(
        {
            year: pool_rows(source.inputs, np.flatnonzero(years == year))
            for year in range(first_used, purchase_year)
        },
        usable,
        outcomes,
        settings,
        purchase_year,
    )
    first_blended = purchase_year - settings.trio_blend_years
    position = {name: race for race, name in enumerate(stage.race_ids)}
    trios = [
        PredictedTrios(
            race,
            pool_list(stage_orders(source.inputs, race), "trio"),
            expected_trio_payouts(source, race, index),
        )
        for index, name in enumerate(source.predictions.race_ids)
        if (race := position.get(name)) is not None and years[race] >= first_blended
    ]
    fitted = fit_year_blend(trios, usable, outcomes, years, first_blended)
    if fitted is None:
        raise ValueError("no earlier predicted trio market fits the blend")
    return models, TrioMarketBlend(cast(float, fitted["model"]), cast(float, fitted["market"]))


def _history(inputs: StageInputs, source: OddsSource) -> tuple[WinnerOutputs, int]:
    """Return the saved win predictions for every row, NaN before the first predicted year."""
    saved, stage = source.inputs.predictions, source.inputs.stage
    rows = len(saved.horse_ids)
    if (
        inputs.race_ids[-len(stage.race_ids) :] != stage.race_ids
        or inputs.horse_ids[-rows:] != saved.horse_ids
    ):
        raise ValueError("the saved predictions must cover the last races of the inputs")
    columns = []
    for values in (saved.log_market_share, saved.log_win, saved.final_win_odds):
        column = np.full(len(inputs.horse_ids), np.nan)
        column[-rows:] = values
        columns.append(column)
    return WinnerOutputs(*columns), int(stage.years[0])


def _races(plan: YearlyFoldPlan) -> tuple[IntArray, IntArray]:
    return np.array(plan.train_races, dtype=np.int64), np.array(plan.valid_races, dtype=np.int64)


__all__ = ["StageModelSet", "find_required_columns", "fit_final_models"]
