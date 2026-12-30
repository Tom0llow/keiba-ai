"""Train the combination odds year by year and predict each year out of sample (ADR-064).

A purchase year is predicted from results usable before its first freeze: the boosters from
the years before last, early stopping, the payout ratio and the latest races of the trio
market blend from last year. Nothing here returns or reports an error measure.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from time import perf_counter

import numpy as np
import pyarrow as pa

from models.dataset.combination_arrays import POOLS, CombinationOutcomes, Pool
from models.dataset.stage_arrays import (
    MINIMUM_STAGE_RUNNERS,
    BoolArray,
    Float32Array,
    FloatArray,
)
from models.evaluation.yearly_folds import YearlyFoldPlan, plan_yearly_folds
from models.experiments.combination_odds import (
    CombinationInputs,
    OddsModel,
    PoolRows,
    PoolSettings,
    fit_odds_model,
    pool_list,
    pool_rows,
    predict_odds,
    stage_orders,
)
from models.experiments.stage_walk_forward import StageCalendar
from models.probability.trio_market_blend import TrioChoice, fit_trio_market_blend
from models.serialization.combination_odds_predictions import prediction_table

type Progress = Callable[[Mapping[str, object]], None]


@dataclass(frozen=True)
class CombinationOddsSettings:
    """Hold the settings of one walk-forward run.

    Purchase year ``Y`` trains on the ``training_years`` years up to ``Y - 2`` and fits its
    trio blend on the ``trio_blend_years`` years up to ``Y - 1``, as far as they exist.
    """

    training_years: int
    payout_ratio_bands: int
    trio_blend_years: int
    pools: Mapping[Pool, PoolSettings]

    def __post_init__(self) -> None:
        """Reject empty windows and missing pools."""
        if min(self.training_years, self.payout_ratio_bands, self.trio_blend_years) < 1:
            raise ValueError("training, payout ratio and blend windows must be positive")
        if set(self.pools) != set(POOLS):
            raise ValueError("settings must cover every pool")

    def first_used_year(self, purchase_year: int, first_available: int) -> int:
        """Return the first year whose final odds train the models of a purchase year."""
        return max(first_available, purchase_year - 1 - self.training_years)


@dataclass(frozen=True)
class CombinationOddsRun:
    """Hold every year's predictions and the fitted constants of each purchase year."""

    predictions: pa.Table
    delayed: pa.Table | None
    folds: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class PredictedTrios:
    """Hold one race's trio probabilities and expected payouts for a later blend."""

    race: int
    probabilities: FloatArray
    expected_payouts: FloatArray


def predict_combination_odds_yearly(
    inputs: CombinationInputs,
    label_usable_after: tuple[datetime, ...],
    outcomes: CombinationOutcomes,
    settings: CombinationOddsSettings,
    *,
    delayed: CombinationInputs | None = None,
    progress: Progress | None = None,
) -> CombinationOddsRun:
    """Train and predict every purchase year that has place models.

    Args:
        inputs: The races of consecutive years; the last one is only predicted.
        label_usable_after: The time from which each race's result is usable, for every race
            before the last year.
        outcomes: The final odds and payouts of the same races. Results of the last year are
            neither needed nor accepted.
        settings: The windows and booster settings.
        delayed: The same races as an older odds publication showed them. The models of the
            normal inputs predict them; they never train one.
        progress: Receives the year, the iterations and the elapsed time; never an error.

    Raises:
        ValueError: If the results do not cover exactly the races before the last year, or
            no year has place models.
    """
    years = inputs.stage.years
    last_year = int(years[-1])
    known = int(np.count_nonzero(years < last_year))
    if (
        outcomes.race_ids != inputs.stage.race_ids[:known]
        or len(label_usable_after) != known
        or not known
    ):
        raise ValueError("results must cover exactly the races before the last year")
    placed = np.array([scores is not None for scores in inputs.predictions.second_scores])
    if not placed.any():
        raise ValueError("no purchase year has place models")
    first_year = int(years[placed].min())
    if delayed is not None and set(range(first_year, last_year + 1)) - set(
        delayed.stage.years.tolist()
    ):
        raise ValueError("delayed inputs must hold races of every predicted year")
    plans = plan_yearly_folds(
        StageCalendar.of(inputs.stage, label_usable_after),
        train_start_year=int(years[0]),
        test_years=range(first_year, last_year + 1),
    )
    cache: dict[int, Mapping[Pool, PoolRows]] = {}
    trios: list[PredictedTrios] = []
    tables: list[pa.Table] = []
    delayed_tables: list[pa.Table] = []
    folds: list[dict[str, object]] = []
    for plan in plans:
        started = perf_counter()
        year = plan.test_year
        first_used = settings.first_used_year(year, int(years[0]))
        for needed in range(first_used, year + 1):
            if needed not in cache:
                cache[needed] = pool_rows(inputs, np.flatnonzero(years == needed))
        for old in [cached for cached in cache if cached < first_used]:
            del cache[old]
        usable = np.zeros(len(years), dtype=np.bool_)
        usable[[*plan.train_races, *plan.valid_races]] = True
        models = fit_year_models(
            {used: cache[used] for used in range(first_used, year)},
            usable,
            outcomes,
            settings,
            year,
        )
        blend = fit_year_blend(trios, usable, outcomes, years, year - settings.trio_blend_years)
        odds = _predicted(models, cache[year])
        tables.append(_table(inputs, year, odds, cache[year]))
        ratio = models["trio"].payout_ratio
        trios.extend(
            PredictedTrios(
                race,
                pool_list(stage_orders(inputs, race), "trio"),
                ratio.apply(values.astype(np.float64)),
            )
            for race, values in zip(cache[year]["trio"].races.tolist(), odds["trio"], strict=True)
        )
        if delayed is not None:
            late = pool_rows(delayed, np.flatnonzero(delayed.stage.years == year))
            delayed_tables.append(_table(delayed, year, _predicted(models, late), late))
        folds.append(_fold(inputs, plan, first_used, usable, label_usable_after, models, blend))
        if progress is not None:
            progress(
                {
                    "year": year,
                    **{f"{pool}_iterations": models[pool].booster.iterations for pool in POOLS},
                    "year_seconds": perf_counter() - started,
                }
            )
    return CombinationOddsRun(
        pa.concat_tables(tables).combine_chunks(),
        pa.concat_tables(delayed_tables).combine_chunks() if delayed_tables else None,
        tuple(folds),
    )


def fit_year_models(
    years: Mapping[int, Mapping[Pool, PoolRows]],
    usable: BoolArray,
    outcomes: CombinationOutcomes,
    settings: CombinationOddsSettings,
    purchase_year: int,
) -> dict[Pool, OddsModel]:
    """Fit every pool of one purchase year.

    Args:
        years: The rows of consecutive years up to the one before the purchase year.
        usable: One mark per race of the inputs; the others stay out of every fit.
        outcomes: The results of the leading races of the inputs.
        settings: The windows and booster settings.
        purchase_year: The year to predict; it also seeds the row samples.
    """
    return {
        pool: _fit_pool(
            pool,
            {year: rows[pool] for year, rows in years.items()},
            usable,
            outcomes,
            settings,
            purchase_year,
        )
        for pool in POOLS
    }


def _fit_pool(
    pool: Pool,
    years: Mapping[int, PoolRows],
    usable: BoolArray,
    outcomes: CombinationOutcomes,
    settings: CombinationOddsSettings,
    purchase_year: int,
) -> OddsModel:
    """Fit one pool on all years but the last, which stops early and fits the ratio."""
    parts: list[tuple[Float32Array, Float32Array]] = []
    for rows in years.values():
        kept = rows.of_races(usable[rows.races])
        final = rows.align([outcomes.final_odds[pool][race] for race in rows.races.tolist()])
        parts.append((rows.features[kept], final[kept].astype(np.float32)))
    last = list(years.values())[-1]
    paid = last.align([_payouts(outcomes, pool, race) for race in last.races.tolist()])
    won = last.of_races(usable[last.races]) & (paid > 0)
    pool_settings = settings.pools[pool]
    seed = pool_settings.trees.parameters["seed"]
    if not isinstance(seed, int):
        raise ValueError("the booster seed must be an integer")
    return fit_odds_model(
        pool,
        parts[:-1],
        parts[-1],
        (last.features[won], paid[won]),
        pool_settings,
        # One entropy per pair of years: a sample depends on no other year or pool.
        seeds=[(seed, purchase_year, year) for year in years],
        payout_ratio_bands=settings.payout_ratio_bands,
    )


def _payouts(outcomes: CombinationOutcomes, pool: Pool, race: int) -> FloatArray:
    """Return a race's payouts; an unsettled race paid nobody that anyone knows of."""
    values = outcomes.payouts[pool][race]
    return np.zeros(len(outcomes.final_odds[pool][race])) if values is None else values


def fit_year_blend(
    trios: Sequence[PredictedTrios],
    usable: BoolArray,
    outcomes: CombinationOutcomes,
    years: np.ndarray,
    first_year: int,
) -> dict[str, object] | None:
    """Fit the trio blend on earlier predictions of races with one winning trio.

    Returns the two exponents with the races behind them, or None without a prediction.
    """
    if not trios:
        return None
    choices: list[TrioChoice] = []
    used: list[int] = []
    for item in trios:
        if not usable[item.race] or years[item.race] < first_year:
            continue
        winners = np.flatnonzero(_payouts(outcomes, "trio", item.race) > 0)
        if len(winners) == 1:
            choices.append(TrioChoice(item.probabilities, item.expected_payouts, int(winners[0])))
            used.append(int(years[item.race]))
    blend = fit_trio_market_blend(choices)
    return {
        "model": blend.model,
        "market": blend.market,
        "races": len(choices),
        "first_year": min(used),
    }


def _predicted(
    models: Mapping[Pool, OddsModel], rows: Mapping[Pool, PoolRows]
) -> dict[Pool, list[Float32Array]]:
    return {
        pool: rows[pool].restore(predict_odds(pool, model.booster, rows[pool].features))
        for pool, model in models.items()
    }


def _table(
    inputs: CombinationInputs,
    year: int,
    odds: Mapping[Pool, Sequence[Float32Array]],
    rows: Mapping[Pool, PoolRows],
) -> pa.Table:
    """Keep the races with eight runners or more, which have rows in every pool."""
    races = rows["trio"].races.tolist()
    large = inputs.stage.sizes[rows["quinella"].races] >= MINIMUM_STAGE_RUNNERS
    return prediction_table(
        [year] * len(races),
        [inputs.stage.race_ids[race] for race in races],
        [inputs.stage.horse_numbers[inputs.rows(race)] for race in races],
        {
            "quinella": [
                values
                for values, kept in zip(odds["quinella"], large.tolist(), strict=True)
                if kept
            ],
            "wide": odds["wide"],
            "trio": odds["trio"],
        },
    )


def _fold(
    inputs: CombinationInputs,
    plan: YearlyFoldPlan,
    first_used: int,
    usable: BoolArray,
    label_usable_after: tuple[datetime, ...],
    models: Mapping[Pool, OddsModel],
    blend: dict[str, object] | None,
) -> dict[str, object]:
    """Describe one purchase year: its constants, row counts and label boundary."""
    years = inputs.stage.years
    window = (years >= first_used) & (years < plan.test_year)
    return {
        "purchase_year": plan.test_year,
        "predicted_races": int(
            np.count_nonzero(
                (years == plan.test_year) & (inputs.stage.sizes >= MINIMUM_STAGE_RUNNERS)
            )
        ),
        "market_exponents": list(inputs.market_exponents[plan.test_year]),
        "pools": {
            pool: {
                "iterations": models[pool].booster.iterations,
                "train_rows": models[pool].train_rows,
                "early_stopping_rows": models[pool].early_stopping_rows,
                "payout_ratio": {
                    "edges": list(models[pool].payout_ratio.edges),
                    "ratios": list(models[pool].payout_ratio.ratios),
                    "hits": list(models[pool].payout_ratio.hits),
                },
            }
            for pool in POOLS
        },
        "trio_blend": blend,
        "races_with_late_labels": int(np.count_nonzero(window & ~usable)),
        "last_label_usable_after": max(
            label_usable_after[race] for race in np.flatnonzero(window & usable).tolist()
        ).isoformat(),
    }


__all__ = [
    "CombinationOddsRun",
    "CombinationOddsSettings",
    "PredictedTrios",
    "fit_year_blend",
    "fit_year_models",
    "predict_combination_odds_yearly",
]
