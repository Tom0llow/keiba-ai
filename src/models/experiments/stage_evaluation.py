"""Score saved stage predictions against the market and simpler probability models (ADR-062).

Only the requested years are scored: the caller passes no other result. The baselines
share the win probabilities of the stage models, so a difference shows what the second and
third place models add.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Container, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, cast

import numpy as np

from models.dataset.stage_arrays import (
    EXCLUSIONS,
    MINIMUM_STAGE_RUNNERS,
    BoolArray,
    FloatArray,
    StageLabels,
)
from models.evaluation.probability_metrics import paired_bootstrap_comparison
from models.evaluation.stage_metrics import LOSS_NAMES, BandTotals, top3_losses
from models.probability.conditional_logit import chosen_log_loss, race_log_softmax
from models.probability.ordered_top3 import combine_stages, top3_marginals
from models.probability.plackett_luce import OrderProbabilities
from models.serialization.stage_predictions import StagePredictions

FORMAT: Final = "stage_probability_evaluation"
FORMAT_VERSION: Final = 1
STAGE: Final = "stage_models"
METHODS: Final[Mapping[str, str]] = {
    STAGE: "win blend, then second place given the winner, then third place",
    "one_strength_with_exponents": "win blend; log win probability times the fitted exponents",
    "one_strength": "win blend expanded with one strength per horse",
    "market": "five-minute win market expanded with one strength per horse",
    "market_with_exponents": "five-minute win market with its fitted exponents",
}
WINNER_METHODS: Final[Mapping[str, str]] = {
    "market": "five-minute win market",
    "winner_model": "winner model alone",
    "win_blend": "winner model, five-minute market and predicted final odds",
    "final_market": "final win odds, known only after the race; for reference",
}
LIMITATIONS: Final = (
    "The model was designed while looking at results up to 2025, so these values are optimistic; "
    "only 2026 is an independent check (ADR-061).",
    "Intervals resample races. They do not contain the variation between training seeds.",
    "Races with a runner without final odds or with tied places are left out and counted.",
    "The place models are trained on eight runners or more; smaller fields are extrapolated.",
)
_CALIBRATED = (STAGE, "one_strength_with_exponents", "one_strength")
_BAND_VALUES = ("win", "top2", "top3", "actual_win", "actual_top2", "actual_top3")
_TICKETS = ("quinella", "wide", "trio")


@dataclass(frozen=True)
class EvaluationSettings:
    """Hold the scored years, the bootstrap and the probability bands."""

    score_years: tuple[int, ...]
    bootstrap_resamples: int
    bootstrap_seed: int
    bootstrap_confidence: float
    win_probability_bands: tuple[float, ...]
    ticket_probability_bands: tuple[float, ...]


@dataclass(frozen=True)
class _Exponents:
    second: float
    third: float
    market_second: float
    market_third: float


@dataclass
class _Losses:
    """Collect the losses of every method, race by race."""

    years: list[int]
    methods: dict[str, list[FloatArray]]

    @classmethod
    def empty(cls, methods: Sequence[str]) -> _Losses:
        return cls([], {name: [] for name in methods})

    def add(self, year: int, losses: Mapping[str, FloatArray]) -> None:
        self.years.append(year)
        for name, values in losses.items():
            self.methods[name].append(values)


def evaluate_stages(
    predictions: StagePredictions,
    folds: Sequence[Mapping[str, object]],
    labels: StageLabels,
    label_horses: tuple[str, ...],
    settings: EvaluationSettings,
    *,
    delayed: StagePredictions | None = None,
) -> dict[str, object]:
    """Return the scores of ``settings.score_years``.

    ``labels`` must cover exactly the predicted races of those years. Races and field sizes
    come from it for ``delayed`` too: a horse withdrawn after the older publication keeps
    its predicted probability, because nobody could know.

    Raises:
        ValueError: If a year is not predicted or the labels belong to other rows.
    """
    chosen = np.flatnonzero(np.isin(predictions.years, settings.score_years))
    if set(settings.score_years) - set(predictions.years.tolist()):
        raise ValueError("the predictions do not cover every scored year")
    first_row = int(predictions.offsets[chosen[0]])
    last_row = int(predictions.offsets[chosen[-1] + 1])
    if not np.array_equal(np.diff(chosen), np.ones(len(chosen) - 1, dtype=np.int64)):
        raise ValueError("scored years must be consecutive")
    if (
        labels.race_ids != tuple(predictions.race_ids[race] for race in chosen.tolist())
        or label_horses != predictions.horse_ids[first_row:last_row]
        or not np.array_equal(
            labels.offsets, predictions.offsets[chosen[0] :][: len(chosen) + 1] - first_row
        )
    ):
        raise ValueError("labels do not match the predicted rows of the scored years")
    exponents = {
        cast(int, fold["purchase_year"]): _exponents(cast(Mapping[str, float], fold["stages"]))
        for fold in folds
        if fold["stages"] is not None
    }
    report: dict[str, object] = {
        "limitations": list(LIMITATIONS),
        "score_years": list(settings.score_years),
        "races": _race_counts(predictions.years[chosen], labels, exponents),
        "winner": _winner_report(predictions, labels, first_row, last_row, settings),
    }
    report.update(_place_report(predictions, labels, chosen, exponents, settings))
    report["delayed_quotes"] = (
        None
        if delayed is None
        else _delayed_report(predictions, delayed, labels, chosen, exponents, settings)
    )
    return report


def _exponents(stages: Mapping[str, float]) -> _Exponents:
    return _Exponents(
        stages["second_exponent"],
        stages["third_exponent"],
        stages["market_second_exponent"],
        stages["market_third_exponent"],
    )


def _race_counts(
    years: np.ndarray, labels: StageLabels, place_years: Container[int]
) -> list[dict[str, object]]:
    """Count the races of each year and why some are not usable.

    The two place counts are None in a year without place models: nothing is scored there.
    """
    large = np.diff(labels.offsets) >= MINIMUM_STAGE_RUNNERS
    result: list[dict[str, object]] = []
    for year in sorted(set(years.tolist())):
        here = years == year
        reasons = Counter(labels.exclusions[race] for race in np.flatnonzero(here).tolist())
        placed = here & labels.place_races
        counts = [int(np.count_nonzero(placed & size)) for size in (large, ~large)]
        large_count, small_count = counts if year in place_years else (None, None)
        result.append(
            {
                "year": year,
                "predicted": int(np.count_nonzero(here)),
                "winner_scored": int(np.count_nonzero(here & labels.winner_races)),
                "eight_or_more_runners": large_count,
                "five_to_seven_runners": small_count,
                "excluded": {reason: reasons[reason] for reason in EXCLUSIONS},
            }
        )
    return result


def _winner_report(
    predictions: StagePredictions,
    labels: StageLabels,
    first_row: int,
    last_row: int,
    settings: EvaluationSettings,
) -> dict[str, object]:
    """Score the win probabilities in every race with one winner and complete final odds."""
    sizes = np.diff(labels.offsets)
    kept = np.repeat(labels.winner_races, sizes)
    offsets = np.concatenate(([0], np.cumsum(sizes[labels.winner_races]))).astype(np.int64)
    rows = np.arange(first_row, last_row)[kept]
    won = labels.finish_positions[kept] == 1
    years = predictions.years[
        np.searchsorted(predictions.offsets, rows[offsets[:-1]], side="right") - 1
    ]
    losses = {
        "market": predictions.log_market_share[rows],
        "winner_model": predictions.log_win[rows],
        "final_market": race_log_softmax(-np.log(labels.final_win_odds[kept]), offsets),
    }
    by_race = {name: chosen_log_loss(value, won, offsets) for name, value in losses.items()}
    # The blend does not exist in the first years; those races have NaN and are left out.
    blend = predictions.win[rows][won]
    if np.any(blend == 0):
        raise ValueError("a result has no probability")
    by_race["win_blend"] = -np.log(blend)
    blended = ~np.isnan(blend)
    pairs = [("winner_model", "market"), ("win_blend", "market"), ("win_blend", "winner_model")]
    return {
        "methods": dict(WINNER_METHODS),
        "pooled": _winner_means(by_race, np.ones(len(years), dtype=np.bool_)),
        "pooled_years_with_blend": _winner_means(by_race, blended),
        "by_year": [
            {"year": year, **_winner_means(by_race, years == year)}
            for year in sorted(set(years.tolist()))
        ],
        "differences": [
            {
                "method": method,
                "baseline": baseline,
                "races": int(np.count_nonzero(common)),
                **_difference(by_race[method][common], by_race[baseline][common], settings),
            }
            for method, baseline in pairs
            if np.any(common := blended | (method == "winner_model"))
        ],
    }


def _winner_means(by_race: Mapping[str, FloatArray], selected: BoolArray) -> dict[str, object]:
    result: dict[str, object] = {"races": int(np.count_nonzero(selected))}
    for name in WINNER_METHODS:
        values = by_race[name][selected]
        complete = len(values) > 0 and not np.any(np.isnan(values))
        result[name] = float(values.mean()) if complete else None
    return result


def _place_report(
    predictions: StagePredictions,
    labels: StageLabels,
    chosen: np.ndarray,
    exponents: Mapping[int, _Exponents],
    settings: EvaluationSettings,
) -> dict[str, object]:
    """Score the ordered top three of every method, and calibrate the larger fields."""
    losses = {name: _Losses.empty(tuple(METHODS)) for name in ("large", "small")}
    win_bands = {
        name: BandTotals(settings.win_probability_bands, _BAND_VALUES) for name in _CALIBRATED
    }
    tickets = {
        name: BandTotals(settings.ticket_probability_bands, ("predicted", "hit"))
        for name in _TICKETS
    }
    for position in np.flatnonzero(labels.place_races).tolist():
        race = int(chosen[position])
        year = int(predictions.years[race])
        if year not in exponents:
            continue
        finish = labels.finish_positions[labels.offsets[position] : labels.offsets[position + 1]]
        placed = _placed(finish)
        orders = _method_orders(predictions, race, exponents[year])
        large = len(finish) >= MINIMUM_STAGE_RUNNERS
        losses["large" if large else "small"].add(
            year, {name: top3_losses(order, placed) for name, order in orders.items()}
        )
        if large:
            for name, bands in win_bands.items():
                _add_marginals(bands, orders[name], finish)
            _add_tickets(tickets, orders[STAGE], placed)
    return {
        "place_methods": dict(METHODS),
        "eight_or_more_runners": _loss_report(losses["large"], settings),
        "five_to_seven_runners": _loss_report(losses["small"], settings),
        "win_probability_bands": {name: bands.report() for name, bands in win_bands.items()},
        "ticket_probability_bands": {name: bands.report() for name, bands in tickets.items()},
    }


def _placed(finish: np.ndarray) -> tuple[int, int, int]:
    first, second, third = (int(np.flatnonzero(finish == place)[0]) for place in (1, 2, 3))
    return first, second, third


def _method_orders(
    predictions: StagePredictions, race: int, exponents: _Exponents
) -> dict[str, OrderProbabilities]:
    rows = slice(int(predictions.offsets[race]), int(predictions.offsets[race + 1]))
    win, log_win = predictions.win[rows], predictions.log_win[rows]
    share = predictions.log_market_share[rows]
    second = predictions.second_scores[race]
    if second is None:
        raise ValueError("a scored race has no place prediction")
    market = np.exp(share)
    market = market / market.sum()
    return {
        STAGE: combine_stages(win, second.astype(np.float64), predictions.third_scores[rows]),
        "one_strength_with_exponents": _one_strength(
            win, exponents.second * log_win, exponents.third * log_win
        ),
        "one_strength": _one_strength(win, np.log(win), np.log(win)),
        "market": _one_strength(market, share, share),
        "market_with_exponents": _one_strength(
            market, exponents.market_second * share, exponents.market_third * share
        ),
    }


def _one_strength(win: FloatArray, second: FloatArray, third: FloatArray) -> OrderProbabilities:
    """Expand win probabilities when the second place does not depend on who won."""
    return combine_stages(win, np.broadcast_to(second, (len(win), len(win))), third)


def _add_marginals(bands: BandTotals, orders: OrderProbabilities, finish: np.ndarray) -> None:
    marginals = top3_marginals(orders)
    actual = [((finish >= 1) & (finish <= last)).astype(np.float64) for last in (1, 2, 3)]
    bands.add(marginals.win, marginals.win, marginals.top2, marginals.top3, *actual)


def _add_tickets(
    tickets: Mapping[str, BandTotals], orders: OrderProbabilities, placed: tuple[int, int, int]
) -> None:
    """Add every pair and trio of one race once, with its hit."""
    size = len(orders.exacta)
    low, high = np.triu_indices(size, 1)
    first_two = np.isin(low, placed[:2]) & np.isin(high, placed[:2])
    first_three = np.isin(low, placed) & np.isin(high, placed)
    tickets["quinella"].add(
        orders.quinella[low, high], orders.quinella[low, high], first_two.astype(np.float64)
    )
    tickets["wide"].add(
        orders.wide[low, high], orders.wide[low, high], first_three.astype(np.float64)
    )
    a, b, c = np.indices((size, size, size)).reshape(3, -1)
    rising = (a < b) & (b < c)
    a, b, c = a[rising], b[rising], c[rising]
    hit = np.isin(a, placed) & np.isin(b, placed) & np.isin(c, placed)
    probability = orders.trio[a, b, c]
    tickets["trio"].add(probability, probability, hit.astype(np.float64))


def _loss_report(losses: _Losses, settings: EvaluationSettings) -> dict[str, object]:
    years = np.array(losses.years, dtype=np.int64)
    if not len(years):
        return {"races": 0, "pooled": None, "by_year": [], "differences": []}
    values = {name: np.stack(rows) for name, rows in losses.methods.items()}
    return {
        "races": len(years),
        "pooled": _means(values, np.ones(len(years), dtype=np.bool_)),
        "by_year": [
            {
                "year": year,
                "races": int(np.count_nonzero(years == year)),
                "losses": _means(values, years == year),
            }
            for year in sorted(set(years.tolist()))
        ],
        "differences": [
            {
                "method": STAGE,
                "baseline": name,
                "loss": loss,
                **_difference(values[STAGE][:, column], values[name][:, column], settings),
            }
            for name in METHODS
            if name != STAGE
            for column, loss in enumerate(LOSS_NAMES)
        ],
    }


def _means(values: Mapping[str, FloatArray], selected: BoolArray) -> dict[str, dict[str, float]]:
    return {
        name: dict(zip(LOSS_NAMES, table[selected].mean(axis=0).tolist(), strict=True))
        for name, table in values.items()
    }


def _difference(
    method: FloatArray, baseline: FloatArray, settings: EvaluationSettings
) -> dict[str, object]:
    """Return the mean paired difference and its interval over races, not over seeds."""
    comparison = paired_bootstrap_comparison(
        method,
        baseline,
        resamples=settings.bootstrap_resamples,
        seed=settings.bootstrap_seed,
        confidence=settings.bootstrap_confidence,
    )
    return {
        "mean_difference": comparison.mean_difference,
        "interval_lower": comparison.confidence_interval_lower,
        "interval_upper": comparison.confidence_interval_upper,
    }


def _delayed_report(
    predictions: StagePredictions,
    delayed: StagePredictions,
    labels: StageLabels,
    chosen: np.ndarray,
    exponents: Mapping[int, _Exponents],
    settings: EvaluationSettings,
) -> dict[str, object]:
    """Compare the same races predicted from the normal and from the older publication."""
    position_of = {name: race for race, name in enumerate(delayed.race_ids)}
    names = (STAGE, "market")
    normal, older = _Losses.empty(names), _Losses.empty(names)
    counts = Counter[str]()
    for position in np.flatnonzero(labels.stage_races).tolist():
        race = int(chosen[position])
        year = int(predictions.years[race])
        if year not in exponents:
            continue
        late = position_of.get(predictions.race_ids[race])
        if late is None:
            counts["not_predicted"] += 1
            continue
        rows = slice(int(labels.offsets[position]), int(labels.offsets[position + 1]))
        placed = _placed(labels.finish_positions[rows])
        base = int(predictions.offsets[race])
        horses = predictions.horse_ids[base : int(predictions.offsets[race + 1])]
        late_horses = delayed.horse_ids[int(delayed.offsets[late]) : int(delayed.offsets[late + 1])]
        if any(horses[index] not in late_horses for index in placed):
            counts["placed_horse_not_on_sale"] += 1
            continue
        counts["other_runners"] += set(horses) != set(late_horses)
        late_placed = tuple(late_horses.index(horses[index]) for index in placed)
        for losses, source, index, result in (
            (normal, predictions, race, placed),
            (older, delayed, late, cast(tuple[int, int, int], late_placed)),
        ):
            orders = _method_orders(source, index, exponents[year])
            losses.add(year, {name: top3_losses(orders[name], result) for name in names})
    report: dict[str, object] = {
        "races": len(normal.years),
        "races_with_other_runners": counts["other_runners"],
        "races_not_predicted": counts["not_predicted"],
        "races_with_a_placed_horse_not_on_sale": counts["placed_horse_not_on_sale"],
    }
    if not normal.years:
        return {**report, "normal": None, "delayed": None, "differences": []}
    everything = np.ones(len(normal.years), dtype=np.bool_)
    tables = [
        {name: np.stack(rows) for name, rows in part.methods.items()} for part in (normal, older)
    ]
    return {
        **report,
        "normal": _means(tables[0], everything),
        "delayed": _means(tables[1], everything),
        "differences": [
            {
                "method": name,
                "loss": loss,
                **_difference(tables[1][name][:, column], tables[0][name][:, column], settings),
            }
            for name in names
            for column, loss in enumerate(LOSS_NAMES)
        ],
    }


__all__ = [
    "FORMAT",
    "FORMAT_VERSION",
    "LIMITATIONS",
    "METHODS",
    "EvaluationSettings",
    "evaluate_stages",
]
