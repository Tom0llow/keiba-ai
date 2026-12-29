"""Train the stage models year by year and predict each year out of sample (ADR-062).

A purchase year is predicted by models that saw only results usable before its first
freeze. The place models of a year train on the winner predictions this loop already made
for earlier years. Nothing here returns or reports a loss.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter

import numpy as np
import pyarrow as pa

from models.dataset.stage_arrays import (
    IntArray,
    StageInputs,
    StageLabels,
    WinnerOutputs,
    rows_of_races,
)
from models.evaluation.yearly_folds import YearlyFoldPlan, plan_yearly_folds
from models.experiments.stage_models import (
    PlaceModels,
    StageTreeSettings,
    WinnerModel,
    fit_places,
    fit_winner,
    predict_places,
    predict_winner,
)
from models.serialization.stage_predictions import prediction_table

type Progress = Callable[[Mapping[str, object]], None]

_NOT_YET = datetime.max.replace(tzinfo=UTC)


@dataclass(frozen=True)
class WalkForwardSettings:
    """Hold the years and booster settings of one walk-forward run.

    The winner model predicts from ``winner_first_year`` on and the place models from
    ``stage_first_year`` on, which needs two earlier years of winner predictions.
    """

    winner_train_start_year: int
    winner_first_year: int
    stage_first_year: int
    last_year: int
    trees: StageTreeSettings

    def __post_init__(self) -> None:
        """Reject years that leave a stage without training or early stopping."""
        if self.winner_train_start_year > self.winner_first_year - 2:
            raise ValueError("winner_first_year must be at least winner_train_start_year + 2")
        if self.winner_first_year > self.stage_first_year - 2:
            raise ValueError("stage_first_year must be at least winner_first_year + 2")
        if self.stage_first_year > self.last_year:
            raise ValueError("last_year must not be earlier than stage_first_year")


@dataclass(frozen=True)
class WalkForwardResult:
    """Hold every year's predictions and the fitted constants of each purchase year."""

    predictions: pa.Table
    delayed: pa.Table | None
    folds: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class StageCalendar:
    """Hold the race-level times that decide a yearly split.

    Results may be given for the leading races only; the others count as not yet usable.
    """

    years: IntArray
    freeze_at: tuple[datetime, ...]
    label_usable_after: tuple[datetime, ...]

    @classmethod
    def of(cls, inputs: StageInputs, label_usable_after: tuple[datetime, ...]) -> StageCalendar:
        """Return the calendar of all input races from the results known so far."""
        waiting = len(inputs.race_ids) - len(label_usable_after)
        if waiting < 0:
            raise ValueError("results cover more races than the inputs")
        return cls(inputs.years, inputs.freeze_at, label_usable_after + (_NOT_YET,) * waiting)


def predict_yearly(
    inputs: StageInputs,
    labels: StageLabels,
    settings: WalkForwardSettings,
    *,
    delayed: StageInputs | None = None,
    progress: Progress | None = None,
) -> WalkForwardResult:
    """Train and predict every purchase year.

    Args:
        inputs: The features of every race, from ``winner_train_start_year`` to ``last_year``.
        labels: The results of the leading races of ``inputs``: every year before
            ``last_year``. Results of ``last_year`` are neither needed nor accepted.
        settings: The years and the booster settings.
        delayed: The same races as they looked with an older odds publication. They are
            predicted by the same models and never train one.
        progress: Receives the year, the iterations and the elapsed time; never a loss.

    Raises:
        ValueError: If the labels or the delayed inputs do not fit ``inputs`` and the years.
    """
    _check_labels(inputs, labels, settings.last_year)
    if delayed is not None:
        _check_delayed(inputs, delayed, settings)
    calendar = StageCalendar.of(inputs, labels.label_usable_after)
    winner_plans = plan_yearly_folds(
        calendar,
        train_start_year=settings.winner_train_start_year,
        test_years=range(settings.winner_first_year, settings.last_year + 1),
    )
    stage_plans = {
        plan.test_year: plan
        for plan in plan_yearly_folds(
            calendar,
            train_start_year=settings.winner_first_year,
            test_years=range(settings.stage_first_year, settings.last_year + 1),
        )
    }
    history = _missing_outputs(len(inputs.horse_ids))
    tables: list[pa.Table] = []
    delayed_tables: list[pa.Table] = []
    folds: list[dict[str, object]] = []
    for plan in winner_plans:
        started = perf_counter()
        races = np.array(plan.test_races, dtype=np.int64)
        train, valid = _races(plan)
        winner = fit_winner(inputs, labels, train, valid, settings.trees)
        outputs = predict_winner(inputs, races, winner)
        rows = rows_of_races(inputs.offsets, races)
        history.log_market_share[rows] = outputs.log_market_share
        history.log_win[rows] = outputs.log_win
        history.final_win_odds[rows] = outputs.final_win_odds
        stage_plan = stage_plans.get(plan.test_year)
        places = (
            None
            if stage_plan is None
            else fit_places(inputs, labels, history, *_races(stage_plan), settings.trees)
        )
        tables.append(_predicted(inputs, races, outputs, places))
        if delayed is not None:
            late = np.flatnonzero(delayed.years == plan.test_year)
            late_outputs = predict_winner(delayed, late, winner)
            delayed_tables.append(_predicted(delayed, late, late_outputs, places))
        folds.append(_fold(plan, stage_plan, labels, len(races), winner, places))
        if progress is not None:
            progress(
                {
                    "year": plan.test_year,
                    "races": len(races),
                    "winner_iterations": winner.winner.iterations,
                    "year_seconds": perf_counter() - started,
                }
            )
    return WalkForwardResult(
        pa.concat_tables(tables).combine_chunks(),
        pa.concat_tables(delayed_tables).combine_chunks() if delayed_tables else None,
        tuple(folds),
    )


def _check_labels(inputs: StageInputs, labels: StageLabels, last_year: int) -> None:
    count = len(labels.race_ids)
    if (
        labels.race_ids != inputs.race_ids[:count]
        or not np.array_equal(labels.offsets, inputs.offsets[: count + 1])
        or count != int(np.count_nonzero(inputs.years < last_year))
        or int(inputs.years[-1]) != last_year
    ):
        raise ValueError("labels must cover exactly the races before the last year")


def _check_delayed(
    inputs: StageInputs, delayed: StageInputs, settings: WalkForwardSettings
) -> None:
    """Require the same columns, because trees read them by position, and every year."""
    if delayed.feature_names != inputs.feature_names:
        raise ValueError("delayed inputs must have the columns of the inputs, in their order")
    predicted = set(range(settings.winner_first_year, settings.last_year + 1))
    if predicted - set(delayed.years.tolist()):
        raise ValueError("delayed inputs must hold races of every predicted year")


def _races(plan: YearlyFoldPlan) -> tuple[IntArray, IntArray]:
    return np.array(plan.train_races, dtype=np.int64), np.array(plan.valid_races, dtype=np.int64)


def _missing_outputs(rows: int) -> WinnerOutputs:
    return WinnerOutputs(np.full(rows, np.nan), np.full(rows, np.nan), np.full(rows, np.nan))


def _predicted(
    inputs: StageInputs, races: IntArray, outputs: WinnerOutputs, places: PlaceModels | None
) -> pa.Table:
    placed = None if places is None else predict_places(inputs, races, outputs, places)
    return prediction_table(inputs, races, outputs, placed)


def _fold(
    plan: YearlyFoldPlan,
    stage_plan: YearlyFoldPlan | None,
    labels: StageLabels,
    predicted: int,
    winner: WinnerModel,
    places: PlaceModels | None,
) -> dict[str, object]:
    """Describe one purchase year: its constants, race counts and label boundary."""
    stages: dict[str, object] | None = None
    if places is not None and stage_plan is not None:
        stages = {
            "win_blend": list(places.win_blend),
            "second_exponent": places.second_exponent,
            "third_exponent": places.third_exponent,
            "market_second_exponent": places.market_second_exponent,
            "market_third_exponent": places.market_third_exponent,
            "second_iterations": places.second.iterations,
            "third_iterations": places.third.iterations,
            **_split(stage_plan, labels, places=True),
        }
    return {
        "purchase_year": plan.test_year,
        "predicted_races": predicted,
        "first_freeze_at": plan.audit.test_first_freeze_at.isoformat(),
        "winner": {
            "market_exponent": winner.market_exponent,
            "market_blend": list(winner.market_blend),
            "iterations": winner.winner.iterations,
            **_split(plan, labels, places=False),
        },
        "final_win_odds": {"iterations": winner.final_win_odds.iterations},
        "stages": stages,
    }


def _split(plan: YearlyFoldPlan, labels: StageLabels, *, places: bool) -> dict[str, object]:
    usable = labels.stage_races if places else labels.winner_races
    train, valid = _races(plan)
    return {
        "train_races": int(np.count_nonzero(usable[train])),
        "early_stopping_races": int(np.count_nonzero(usable[valid])),
        "races_with_late_labels": plan.audit.purged_train_races + plan.audit.purged_valid_races,
        "last_label_usable_after": max(
            plan.audit.train_max_label_usable_after, plan.audit.valid_max_label_usable_after
        ).isoformat(),
    }


__all__ = ["StageCalendar", "WalkForwardResult", "WalkForwardSettings", "predict_yearly"]
