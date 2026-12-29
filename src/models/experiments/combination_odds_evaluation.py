"""Score predicted final odds, expected payouts and the blended probabilities (ADR-064).

Only the requested years are scored: the caller passes no other result. The paid-to-predicted
ratio covers every winning combination, not chosen bets, so it is no return on stakes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Final, cast

import numpy as np

from make_features.asof_history.combinations import (
    pair_places,
    runner_pairs,
    runner_trios,
    trio_places,
)
from models.dataset.combination_arrays import (
    PAID_POOLS,
    POOLS,
    CombinationOutcomes,
    PaidPool,
)
from models.dataset.stage_arrays import (
    EXCLUSIONS,
    MINIMUM_STAGE_RUNNERS,
    BoolArray,
    FloatArray,
    IntArray,
    StageLabels,
)
from models.evaluation.stage_metrics import (
    LOSS_NAMES,
    MARGINAL_VALUES,
    TICKET_POOLS,
    BandTotals,
    BootstrapSettings,
    RaceLosses,
    add_marginals,
    add_tickets,
    loss_report,
    mean_losses,
    paired_difference,
    placed_positions,
    ratio_interval,
    top3_losses,
)
from models.experiments.combination_odds import (
    PAYBACK,
    CombinationInputs,
    base_prices,
    blended_orders,
    market_orders,
    pool_list,
    row_weights,
    stage_orders,
)
from models.serialization.combination_odds_predictions import (
    CombinationOddsPredictions,
    OddsFold,
)

FORMAT: Final = "combination_odds_evaluation"
FORMAT_VERSION: Final = 1
WIN_ODDS_COLUMN: Final = "m5_o"
METHODS: Final[Mapping[str, str]] = {
    "baseline": "win and quinella: the freeze-time odds; wide and trio: the payback rate over "
    "the probability that the freeze-time win market implies",
    "predicted": "the predicted final odds, before the payout ratio",
    "expected": "the expected payout: win, the lower of the freeze-time and predicted odds; "
    "other pools, the predicted odds times the payout ratio",
}
STAGE: Final = "stage_models"
BLENDED: Final = "with_trio_market"
JOINT_METHODS: Final[Mapping[str, str]] = {
    BLENDED: "stage models blended with the predicted trio market",
    STAGE: "stage models alone",
}
LIMITATIONS: Final = (
    "The model was designed while looking at results up to 2025, so these values are optimistic; "
    "only 2026 is an independent check (ADR-061).",
    "Paid over predicted covers every winning combination. It is not a return on chosen bets.",
    "Intervals resample races. They hold the payout ratios and boosters fixed, so they contain "
    "neither the error of a ratio fitted on one year nor the variation between training seeds. "
    "The spread of the yearly values shows more.",
    "Past wide and trio odds exist only after the race, so nothing compares freeze-time ones.",
)


@dataclass(frozen=True)
class OddsEvaluationSettings:
    """Hold the scored years, the bootstrap and the reporting bands."""

    score_years: tuple[int, ...]
    bootstrap: BootstrapSettings
    odds_bands: tuple[float, ...]
    win_probability_bands: tuple[float, ...]
    ticket_probability_bands: tuple[float, ...]


@dataclass(frozen=True)
class OddsSource:
    """Hold one version of the freeze-time odds with everything predicted from it.

    ``inputs`` covers exactly the scored years and has the freeze-time win odds as a column.
    """

    inputs: CombinationInputs
    predictions: CombinationOddsPredictions
    folds: Mapping[int, OddsFold]


@dataclass(frozen=True)
class _Prices:
    """Hold one pool of one race in list order: the weights and the odds of each method."""

    weights: FloatArray
    methods: Mapping[str, FloatArray]

    @property
    def complete(self) -> BoolArray:
        """Mark the combinations that have a price from every method."""
        return np.all(np.isfinite(np.stack([self.methods[name] for name in METHODS])), axis=0)


@dataclass
class _Errors:
    """Sum the weighted log errors of every method by year."""

    sums: dict[int, FloatArray] = field(default_factory=dict)

    def add(self, year: int, prices: _Prices, final: FloatArray) -> None:
        """Add the combinations that have a final price and one from every method."""
        odds = np.stack([prices.methods[name] for name in METHODS])
        known = np.isfinite(final) & prices.complete
        errors = np.log(odds[:, known]) - np.log(final[known])
        weights = prices.weights[known]
        total = self.sums.setdefault(year, np.zeros(2 + 2 * len(METHODS)))
        total += np.concatenate(
            (
                [np.count_nonzero(known), weights.sum()],
                errors @ weights,
                errors**2 @ weights,
            )
        )

    def report(self) -> dict[str, object]:
        """Return the pooled and yearly root mean square and mean errors."""
        return {
            "pooled": _error_summary(sum(self.sums.values(), np.zeros(2 + 2 * len(METHODS)))),
            "by_year": [
                {"year": year, **_error_summary(self.sums[year])} for year in sorted(self.sums)
            ],
        }


@dataclass
class _Hits:
    """Collect every winning combination: its race, year, payout and predicted values."""

    rows: list[tuple[int, int, float, float, float]] = field(default_factory=list)

    def add(self, race: int, year: int, prices: _Prices, payouts: FloatArray | None) -> None:
        """Add the paid combinations of one settled race."""
        if payouts is None:
            return
        for index in np.flatnonzero(payouts > 0).tolist():
            predicted, expected = (
                float(prices.methods[name][index]) for name in ("predicted", "expected")
            )
            self.rows.append((race, year, float(payouts[index]), predicted, expected))

    def report(self, settings: OddsEvaluationSettings) -> dict[str, object]:
        """Return paid over predicted, pooled, by year and by band of the expected payout."""
        if not self.rows:
            return {"pooled": None, "by_year": [], "by_expected_payout": []}
        table = np.array(self.rows)
        races, years, expected = table[:, 0], table[:, 1], table[:, 4]
        _, race = np.unique(races, return_inverse=True)
        paid, *values = (np.bincount(race, table[:, column]) for column in (2, 3, 4))
        pooled = _paid_over(table)
        for name, value in zip(("predicted", "expected"), values, strict=True):
            lower, upper = ratio_interval(paid, value, settings.bootstrap)
            pooled[f"paid_over_{name}_lower"] = lower
            pooled[f"paid_over_{name}_upper"] = upper
        edges = (0.0, *settings.odds_bands, np.inf)
        return {
            "pooled": pooled,
            "by_year": [
                {"year": int(year), **_paid_over(table[years == year])} for year in np.unique(years)
            ],
            "by_expected_payout": [
                {
                    "lower": low,
                    "upper": None if np.isinf(high) else high,
                    **_paid_over(table[(expected >= low) & (expected < high)]),
                }
                for low, high in pairwise(edges)
            ],
        }


def evaluate_combination_odds(
    source: OddsSource,
    labels: StageLabels,
    label_horses: tuple[str, ...],
    outcomes: CombinationOutcomes,
    settings: OddsEvaluationSettings,
    *,
    delayed: OddsSource | None = None,
) -> dict[str, object]:
    """Return the scores of ``settings.score_years`` in races with eight runners or more.

    Every result describes the runners of ``source``, also for ``delayed``: a horse withdrawn
    after the older publication keeps its predictions, because nobody could know.

    Raises:
        ValueError: If a side covers other races, runners or years.
    """
    places = _check_source(source, settings.score_years)
    stage = source.inputs.stage
    if (
        labels.race_ids != stage.race_ids
        or label_horses != stage.horse_ids
        or outcomes.race_ids != stage.race_ids
    ):
        raise ValueError("results do not match the predicted runners of the scored years")
    errors = {pool: _Errors() for pool in PAID_POOLS}
    hits = {pool: _Hits() for pool in PAID_POOLS}
    for race in places:
        year = int(stage.years[race])
        prices = _race_prices(source, race, places[race])
        final = _final_odds(source.inputs, labels, outcomes, race)
        for pool in PAID_POOLS:
            errors[pool].add(year, prices[pool], final[pool])
            hits[pool].add(race, year, prices[pool], outcomes.payouts[pool][race])
    return {
        "limitations": list(LIMITATIONS),
        "score_years": list(settings.score_years),
        "races": _race_counts(source, places, labels, outcomes),
        "odds_methods": dict(METHODS),
        "odds_errors": {pool: errors[pool].report() for pool in PAID_POOLS},
        "hits": {pool: hits[pool].report(settings) for pool in PAID_POOLS},
        "joint_probability": _joint_report(source, places, labels, settings),
        "delayed_quotes": None
        if delayed is None
        else _delayed_report(source, places, delayed, labels, outcomes, settings),
    }


def _check_source(source: OddsSource, score_years: Sequence[int]) -> dict[int, int]:
    """Return the position in the odds predictions of every race that has one."""
    stage, predictions = source.inputs.stage, source.predictions
    if set(stage.years.tolist()) != set(score_years) or set(score_years) - set(source.folds):
        raise ValueError("the predictions do not cover exactly the scored years")
    position = {name: index for index, name in enumerate(predictions.race_ids)}
    places: dict[int, int] = {}
    for race in np.flatnonzero(stage.sizes >= MINIMUM_STAGE_RUNNERS).tolist():
        index = position.get(stage.race_ids[race])
        if index is None or not np.array_equal(
            predictions.horse_numbers[index], stage.horse_numbers[source.inputs.rows(race)]
        ):
            raise ValueError("the predicted odds do not match the runners of the stage predictions")
        places[race] = index
    if not places:
        raise ValueError("the scored years have no race with eight runners or more")
    return places


def _race_prices(source: OddsSource, race: int, index: int) -> dict[PaidPool, _Prices]:
    """Return the odds of every method for one race."""
    inputs = source.inputs
    rows = inputs.rows(race)
    fold = source.folds[int(inputs.stage.years[race])]
    quoted = inputs.stage.column(WIN_ODDS_COLUMN)[rows]
    predicted = inputs.predictions.final_win_odds[rows]
    result: dict[PaidPool, _Prices] = {
        "win": _Prices(
            row_weights(inputs.predictions.log_market_share[rows]),
            {
                "baseline": quoted,
                "predicted": predicted,
                "expected": np.minimum(quoted, predicted),
            },
        )
    }
    market = market_orders(inputs, race)
    for pool in POOLS:
        raw = source.predictions.odds[pool][index].astype(np.float64)
        result[pool] = _Prices(
            row_weights(base_prices(pool, market, inputs.quinella.odds[race])),
            {
                "baseline": inputs.quinella.odds[race]
                if pool == "quinella"
                else PAYBACK[pool] / pool_list(market, pool),
                "predicted": raw,
                "expected": fold.payout_ratios[pool].apply(raw),
            },
        )
    return result


def _final_odds(
    inputs: CombinationInputs, labels: StageLabels, outcomes: CombinationOutcomes, race: int
) -> dict[PaidPool, FloatArray]:
    return {
        "win": labels.final_win_odds[inputs.rows(race)],
        **{pool: outcomes.final_odds[pool][race] for pool in POOLS},
    }


def _expected_trios(source: OddsSource, race: int, index: int) -> FloatArray:
    fold = source.folds[int(source.inputs.stage.years[race])]
    raw = source.predictions.odds["trio"][index].astype(np.float64)
    return fold.payout_ratios["trio"].apply(raw)


def _joint_report(
    source: OddsSource,
    places: Mapping[int, int],
    labels: StageLabels,
    settings: OddsEvaluationSettings,
) -> dict[str, object]:
    """Score the ordered top three with and without the trio market."""
    losses = RaceLosses.empty(tuple(JOINT_METHODS))
    win_bands = {
        name: BandTotals(settings.win_probability_bands, MARGINAL_VALUES) for name in JOINT_METHODS
    }
    tickets = {
        name: {
            pool: BandTotals(settings.ticket_probability_bands, ("predicted", "hit"))
            for pool in TICKET_POOLS
        }
        for name in JOINT_METHODS
    }
    for race in np.flatnonzero(labels.stage_races).tolist():
        year = int(source.inputs.stage.years[race])
        blend = source.folds[year].trio_blend
        if blend is None:
            continue
        finish = labels.finish_positions[source.inputs.rows(race)]
        placed = placed_positions(finish)
        orders = {
            BLENDED: blended_orders(
                source.inputs, race, _expected_trios(source, race, places[race]), blend
            ),
            STAGE: stage_orders(source.inputs, race),
        }
        losses.add(year, {name: top3_losses(order, placed) for name, order in orders.items()})
        for name, order in orders.items():
            add_marginals(win_bands[name], order, finish)
            add_tickets(tickets[name], order, placed)
    return {
        "methods": dict(JOINT_METHODS),
        **loss_report(losses, BLENDED, settings.bootstrap),
        "win_probability_bands": {name: bands.report() for name, bands in win_bands.items()},
        "ticket_probability_bands": {
            name: {pool: bands.report() for pool, bands in totals.items()}
            for name, totals in tickets.items()
        },
    }


def _delayed_report(
    source: OddsSource,
    places: Mapping[int, int],
    delayed: OddsSource,
    labels: StageLabels,
    outcomes: CombinationOutcomes,
    settings: OddsEvaluationSettings,
) -> dict[str, object]:
    """Compare the same combinations priced from the normal and from the older publication."""
    late_places = _check_source(delayed, settings.score_years)
    late_race = {delayed.inputs.stage.race_ids[race]: race for race in late_places}
    versions = ("normal", "delayed")
    errors = {name: {pool: _Errors() for pool in PAID_POOLS} for name in versions}
    hits = {name: {pool: _Hits() for pool in PAID_POOLS} for name in versions}
    losses = {name: RaceLosses.empty((BLENDED,)) for name in versions}
    left_out: Counter[PaidPool] = Counter()
    counts: Counter[str] = Counter()
    for race, index in places.items():
        late = late_race.get(source.inputs.stage.race_ids[race])
        if late is None:
            counts["not_predicted"] += 1
            continue
        year = int(source.inputs.stage.years[race])
        numbers, late_numbers = (
            side.inputs.stage.horse_numbers[side.inputs.rows(position)]
            for side, position in ((source, race), (delayed, late))
        )
        counts["compared"] += 1
        counts["other_runners"] += not np.array_equal(numbers, late_numbers)
        prices = _race_prices(source, race, index)
        late_prices = _race_prices(delayed, late, late_places[late])
        final = _final_odds(source.inputs, labels, outcomes, race)
        for pool in PAID_POOLS:
            known, positions = _shared(pool, numbers, late_numbers)
            rows = np.flatnonzero(known)
            # A price that only one version has would leave the two with other combinations.
            priced = prices[pool].complete[rows] & late_prices[pool].complete[positions]
            rows, positions = rows[priced], positions[priced]
            left_out[pool] += len(known) - len(rows)
            payouts = outcomes.payouts[pool][race]
            # Both versions weigh a combination by its freeze-time price.
            weights = prices[pool].weights[rows]
            for name, methods, places_of in (
                ("normal", prices[pool].methods, rows),
                ("delayed", late_prices[pool].methods, positions),
            ):
                part = _Prices(weights, {key: values[places_of] for key, values in methods.items()})
                errors[name][pool].add(year, part, final[pool][rows])
                hits[name][pool].add(race, year, part, None if payouts is None else payouts[rows])
        blend = source.folds[year].trio_blend
        if blend is None or not labels.stage_races[race]:
            continue
        placed = placed_positions(labels.finish_positions[source.inputs.rows(race)])
        late_index = np.searchsorted(late_numbers, numbers[list(placed)])
        late_index = np.minimum(late_index, len(late_numbers) - 1)
        if not np.array_equal(late_numbers[late_index], numbers[list(placed)]):
            counts["placed_horse_not_on_sale"] += 1
            continue
        for name, side, position, place, result in (
            ("normal", source, race, index, placed),
            ("delayed", delayed, late, late_places[late], tuple(late_index.tolist())),
        ):
            orders = blended_orders(
                side.inputs, position, _expected_trios(side, position, place), blend
            )
            losses[name].add(
                year, {BLENDED: top3_losses(orders, cast(tuple[int, int, int], result))}
            )
    return {
        "races": counts["compared"],
        "races_not_predicted": counts["not_predicted"],
        "races_with_other_runners": counts["other_runners"],
        "races_with_a_placed_horse_not_on_sale": counts["placed_horse_not_on_sale"],
        "combinations_left_out": {pool: left_out[pool] for pool in PAID_POOLS},
        **{
            name: {
                "odds_errors": {pool: errors[name][pool].report()["pooled"] for pool in PAID_POOLS},
                "hits": {pool: hits[name][pool].report(settings)["pooled"] for pool in PAID_POOLS},
            }
            for name in versions
        },
        "joint_probability": _delayed_losses(losses, settings.bootstrap),
    }


def _delayed_losses(
    losses: Mapping[str, RaceLosses], bootstrap: BootstrapSettings
) -> dict[str, object] | None:
    if not losses["normal"].years:
        return None
    normal, late = (np.stack(losses[name].methods[BLENDED]) for name in ("normal", "delayed"))
    everything = np.ones(len(normal), dtype=np.bool_)
    means = mean_losses({"normal": normal, "delayed": late}, everything)
    return {
        "races": len(normal),
        **means,
        "differences": [
            {"loss": loss, **paired_difference(late[:, column], normal[:, column], bootstrap)}
            for column, loss in enumerate(LOSS_NAMES)
        ],
    }


def _shared(
    pool: PaidPool, numbers: IntArray, late_numbers: IntArray
) -> tuple[BoolArray, IntArray]:
    """Mark the combinations that both versions list, and find each in the late list."""
    slot = np.minimum(np.searchsorted(late_numbers, numbers), len(late_numbers) - 1)
    present = late_numbers[slot] == numbers
    if pool == "win":
        return present, slot[present]
    size = len(numbers)
    members = runner_trios(size) if pool == "trio" else runner_pairs(size)
    known = np.all([present[part] for part in members], axis=0)
    table = (trio_places if pool == "trio" else pair_places)(len(late_numbers))
    return known, table[tuple(slot[part[known]] for part in members)]


def _race_counts(
    source: OddsSource,
    places: Mapping[int, int],
    labels: StageLabels,
    outcomes: CombinationOutcomes,
) -> list[dict[str, object]]:
    """Count the scored races of each year and why some results are not usable."""
    result: list[dict[str, object]] = []
    years = source.inputs.stage.years
    for year in sorted(set(years.tolist())):
        races = [race for race in places if years[race] == year]
        reasons = Counter(labels.exclusions[race] for race in races)
        result.append(
            {
                "year": year,
                "predicted": len(races),
                "joint_probability_scored": reasons[None]
                if source.folds[year].trio_blend is not None
                else None,
                "excluded_from_joint_probability": {
                    reason: reasons[reason] for reason in EXCLUSIONS
                },
                "without_final_odds": {
                    pool: sum(
                        not np.isfinite(outcomes.final_odds[pool][race]).any() for race in races
                    )
                    for pool in POOLS
                },
                "payout_status": dict(
                    sorted(Counter(outcomes.payout_status[race] for race in races).items())
                ),
            }
        )
    return result


def _error_summary(total: FloatArray) -> dict[str, object]:
    count, weight = int(total[0]), float(total[1])
    summary: dict[str, object] = {"combinations": count}
    for index, name in enumerate(METHODS):
        mean, square = total[2 + index], total[2 + len(METHODS) + index]
        summary[name] = (
            {"rmse": float(np.sqrt(square / weight)), "mean_error": float(mean / weight)}
            if count
            else None
        )
    return summary


def _paid_over(table: FloatArray) -> dict[str, object]:
    paid, predicted, expected = (float(table[:, column].sum()) for column in (2, 3, 4))
    return {
        "winners": len(table),
        "paid_over_predicted": paid / predicted if len(table) else None,
        "paid_over_expected": paid / expected if len(table) else None,
    }


__all__ = [
    "FORMAT",
    "FORMAT_VERSION",
    "LIMITATIONS",
    "METHODS",
    "WIN_ODDS_COLUMN",
    "OddsEvaluationSettings",
    "OddsSource",
    "evaluate_combination_odds",
]
