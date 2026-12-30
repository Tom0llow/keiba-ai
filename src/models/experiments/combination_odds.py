"""Predict final quinella, wide and trio odds from what is known at freeze (ADR-064).

One LightGBM regression per pool learns how the final price of a combination departs from
a base price: the freeze-time quinella, or the win market expanded to pairs and trios. The
paid-to-predicted ratio of last year's winners then turns the prediction into an expected
payout. Prediction functions take no result.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

import numpy as np

from make_features.asof_history.combinations import (
    pair_places,
    runner_pairs,
    runner_trios,
    trio_places,
)
from models.backends.lightgbm_stages import StageBooster, TreeSettings, fit_regression_booster
from models.dataset.combination_arrays import Pool, QuinellaQuotes, require_lengths
from models.dataset.stage_arrays import (
    MINIMUM_STAGE_RUNNERS,
    BoolArray,
    Float32Array,
    FloatArray,
    IntArray,
    StageInputs,
    offsets_of_sizes,
)
from models.market.payout_ratio import PayoutRatio, fit_payout_ratio
from models.probability.conditional_logit import race_log_softmax
from models.probability.ordered_top3 import combine_stages, expand_win_strengths
from models.probability.plackett_luce import OrderProbabilities
from models.probability.trio_market_blend import TrioMarketBlend, blend_trio_market
from models.serialization.stage_predictions import StagePredictions

# What the pools return of the stakes. It only fixes the unit of the base price.
PAYBACK: Final[Mapping[Pool, float]] = {"quinella": 0.775, "wide": 0.775, "trio": 0.75}
HORSE_COLUMNS: Final = ("m5_lp", "m5_l2", "mv_m30", "mv_m120", "early_rel")
RACE_COLUMNS: Final = ("m5_tw", "m5_tq", "surf", "cls", "ent", "fav_lq")
FEATURE_COLUMNS: Final = (*HORSE_COLUMNS, *RACE_COLUMNS)
# Unlikely combinations are many and noisy; their weight falls with the root of the price.
_LOWEST_BASE = -12.0


@dataclass(frozen=True)
class PoolSettings:
    """Hold the booster settings of one pool and the yearly limit of training rows."""

    trees: TreeSettings
    max_rows_per_year: int | None

    def __post_init__(self) -> None:
        """Reject an empty sample."""
        if self.max_rows_per_year is not None and self.max_rows_per_year < 1:
            raise ValueError("max_rows_per_year must be a positive integer")


@dataclass(frozen=True)
class CombinationInputs:
    """Hold everything known at freeze about some races, without any result.

    ``stage`` needs the columns of ``FEATURE_COLUMNS``. ``market_exponents`` holds, for each
    calendar year, the two powers that shrink the win market for second and third place.
    """

    stage: StageInputs
    predictions: StagePredictions
    quinella: QuinellaQuotes
    market_exponents: Mapping[int, tuple[float, float]]

    def __post_init__(self) -> None:
        """Require the same races, runners and years on every side."""
        stage, predictions = self.stage, self.predictions
        if (
            stage.race_ids != predictions.race_ids
            or stage.horse_ids != predictions.horse_ids
            or not np.array_equal(stage.offsets, predictions.offsets)
            or not np.array_equal(stage.horse_numbers, predictions.horse_numbers)
            or stage.race_ids != self.quinella.race_ids
        ):
            raise ValueError("stage predictions and quinella odds must cover the same runners")
        require_lengths("quinella", self.quinella.odds, stage.sizes)
        if set(stage.years.tolist()) - set(self.market_exponents):
            raise ValueError("every year needs its market exponents")

    def rows(self, race: int) -> slice:
        """Return the rows of one race."""
        return slice(int(self.stage.offsets[race]), int(self.stage.offsets[race + 1]))


@dataclass(frozen=True)
class PoolRows:
    """Hold the training or prediction rows of one pool, race by race.

    Within a race the runners are ranked by their win market share, and rows follow the
    dictionary order of the ranks: LightGBM samples rows by position, so this order is part
    of the model. ``positions`` maps each row to its place in the race's list, which follows
    horse numbers.
    """

    races: IntArray
    offsets: IntArray
    features: Float32Array
    positions: IntArray

    def align(self, lists: Sequence[FloatArray]) -> FloatArray:
        """Return the values of one list per race in the order of the rows."""
        if [len(values) for values in lists] != np.diff(self.offsets).tolist():
            raise ValueError("lists must hold one value per combination")
        starts = np.repeat(self.offsets[:-1], np.diff(self.offsets))
        return np.asarray(np.concatenate(lists)[starts + self.positions])

    def restore[T: np.generic](
        self, values: np.ndarray[tuple[int], np.dtype[T]]
    ) -> list[np.ndarray[tuple[int], np.dtype[T]]]:
        """Return one list per race from values in the order of the rows."""
        starts = np.repeat(self.offsets[:-1], np.diff(self.offsets))
        flat = np.empty_like(values)
        flat[starts + self.positions] = values
        return np.split(flat, self.offsets[1:-1])

    def of_races(self, chosen: BoolArray) -> BoolArray:
        """Mark the rows of the marked races, one mark per race of ``races``."""
        return np.repeat(chosen, np.diff(self.offsets))


@dataclass(frozen=True)
class OddsModel:
    """Hold the booster and the payout ratio of one pool and purchase year.

    The two counts are the sampled rows that trained the booster and that stopped it early.
    """

    pool: Pool
    booster: StageBooster
    payout_ratio: PayoutRatio
    train_rows: int
    early_stopping_rows: int


def market_orders(inputs: CombinationInputs, race: int) -> OrderProbabilities:
    """Return the ordered top three that the freeze-time win market implies."""
    share = inputs.predictions.log_market_share[inputs.rows(race)]
    second, third = inputs.market_exponents[int(inputs.stage.years[race])]
    win = np.exp(share)
    return expand_win_strengths(win / win.sum(), second * share, third * share)


def stage_orders(inputs: CombinationInputs, race: int) -> OrderProbabilities:
    """Return the ordered top three of the stage models."""
    rows, second = inputs.rows(race), inputs.predictions.second_scores[race]
    if second is None:
        raise ValueError("a race has no place prediction")
    predictions = inputs.predictions
    return combine_stages(
        predictions.win[rows], second.astype(np.float64), predictions.third_scores[rows]
    )


def blended_orders(
    inputs: CombinationInputs, race: int, expected_trio_payouts: FloatArray, blend: TrioMarketBlend
) -> OrderProbabilities:
    """Return the stage models' distribution, blended with the predicted trio market."""
    return blend_trio_market(
        stage_orders(inputs, race), market_orders(inputs, race), expected_trio_payouts, blend
    )


def pool_list(orders: OrderProbabilities, pool: Pool) -> FloatArray:
    """Return the probability of every combination of a pool, in horse-number order."""
    size = len(orders.exacta)
    if pool == "trio":
        return np.asarray(orders.trio[runner_trios(size)])
    return np.asarray((orders.quinella if pool == "quinella" else orders.wide)[runner_pairs(size)])


def base_prices(pool: Pool, market: OrderProbabilities, quinella_odds: FloatArray) -> FloatArray:
    """Return the log base price of every combination of a pool, in horse-number order.

    The base price is a share of the pool, so a combination twice as likely has twice the
    price. A pair without a quinella price takes the share that the win market implies.
    """
    implied = np.log(pool_list(market, pool))
    if pool == "quinella":
        quoted = quinella_log_shares(quinella_odds)
        return np.where(np.isfinite(quoted), quoted, implied)
    # Three pairs of every race win the wide pool.
    return implied - np.log(3) if pool == "wide" else implied


def quinella_log_shares(odds: FloatArray) -> FloatArray:
    """Return the log share of each pair in the inverse odds; NaN without a price."""
    if not np.any(np.isfinite(odds)):
        return np.full(len(odds), np.nan)
    strength = 1 / odds
    return np.asarray(np.log(strength) - np.log(np.nansum(strength)))


def row_weights(base: FloatArray | Float32Array) -> np.ndarray:
    """Return the weight of each combination in training and in every error measure."""
    return np.asarray(np.exp(np.clip(base, _LOWEST_BASE, 0) / 2))


def pool_stage_columns(pool: Pool) -> tuple[str | None, ...]:
    """Return the stage column behind each feature of ``pool_rows``, or None.

    The prices, the shares that other models predict and the number of runners come from
    elsewhere.
    """
    prices, horses = (4, 3) if pool == "trio" else (3, 2)
    of_horse = (None, None, None, *HORSE_COLUMNS)
    return ((None,) * prices + of_horse * horses) + (None, *RACE_COLUMNS)


def pool_rows(inputs: CombinationInputs, races: Sequence[int] | IntArray) -> dict[Pool, PoolRows]:
    """Build the feature rows of every pool for the given races.

    The quinella has rows for every race, wide and trio for eight runners or more. The first
    column is the log base price that the model starts from.
    """
    stage, predictions = inputs.stage, inputs.predictions
    log_final_share = race_log_softmax(-np.log(predictions.final_win_odds), stage.offsets)
    horses = np.stack(
        (
            predictions.log_market_share,
            log_final_share,
            predictions.log_win,
            *(stage.column(name) for name in HORSE_COLUMNS),
        ),
        axis=1,
    ).astype(np.float32)
    race_values = np.stack([stage.column(name) for name in RACE_COLUMNS], axis=1).astype(np.float32)
    parts: dict[Pool, list[tuple[int, Float32Array, IntArray]]] = {
        "quinella": [],
        "wide": [],
        "trio": [],
    }
    for race in np.asarray(races, dtype=np.int64).tolist():
        rows = inputs.rows(race)
        size = rows.stop - rows.start
        market = market_orders(inputs, race)
        odds = inputs.quinella.odds[race]
        ranked = np.argsort(-predictions.log_market_share[rows], kind="stable")
        block = horses[rows][ranked]
        shared = np.concatenate(([np.float32(size)], race_values[rows.start]))
        shares = quinella_log_shares(odds)
        pairs, trios = runner_pairs(size), runner_trios(size)
        ranked_pairs = pair_places(size)[ranked[pairs[0]], ranked[pairs[1]]]
        for pool in ("quinella", "wide", "trio"):
            if pool != "quinella" and size < MINIMUM_STAGE_RUNNERS:
                continue
            base = base_prices(pool, market, odds)
            members: tuple[IntArray, ...]
            if pool == "trio":
                members, places = trios, trio_places(size)[tuple(ranked[part] for part in trios)]
                sides = [
                    shares[pair_places(size)[ranked[trios[a]], ranked[trios[b]]]]
                    for a, b in ((0, 1), (0, 2), (1, 2))
                ]
                prices = [base[places], *sides]
            else:
                members, places = pairs, ranked_pairs
                implied = np.log(pool_list(market, pool))
                prices = [base[places], implied[places], shares[places]]
            features = np.concatenate(
                (
                    np.stack(prices, axis=1).astype(np.float32),
                    *(block[part] for part in members),
                    np.broadcast_to(shared, (len(places), len(shared))),
                ),
                axis=1,
            )
            parts[pool].append((race, features, places))
    return {pool: _joined(blocks) for pool, blocks in parts.items() if blocks}


def fit_odds_model(
    pool: Pool,
    train: Sequence[tuple[Float32Array, Float32Array]],
    valid: tuple[Float32Array, Float32Array],
    winners: tuple[Float32Array, FloatArray],
    settings: PoolSettings,
    *,
    seeds: Sequence[Sequence[int]],
    payout_ratio_bands: int,
) -> OddsModel:
    """Fit one pool of one purchase year.

    Args:
        pool: The pool to predict.
        train: Features and final odds of each training year; rows without odds are NaN.
        valid: The same of the early-stopping year.
        winners: Features and payouts of the early-stopping year's winning combinations.
        settings: The booster settings and the yearly row limit.
        seeds: The entropy of each year's sample, the training years first.
        payout_ratio_bands: The number of bands of the payout ratio.
    """
    sampled = [
        _sampled(*part, settings.max_rows_per_year, seed)
        for part, seed in zip((*train, valid), seeds, strict=True)
    ]
    features = np.concatenate([part[0] for part in sampled[:-1]])
    odds = np.concatenate([part[1] for part in sampled[:-1]])
    valid_features, valid_odds = sampled[-1]
    booster = fit_regression_booster(
        features,
        _target(pool, features, odds),
        valid_features,
        _target(pool, valid_features, valid_odds),
        settings.trees,
        train_weights=row_weights(features[:, 0]),
        valid_weights=row_weights(valid_features[:, 0]),
    )
    predicted = predict_odds(pool, booster, winners[0]).astype(np.float64)
    ratio = fit_payout_ratio(predicted, winners[1], bands=payout_ratio_bands)
    return OddsModel(pool, booster, ratio, len(features), len(valid_features))


def predict_odds(pool: Pool, booster: StageBooster, features: Float32Array) -> Float32Array:
    """Return the predicted final odds of each row, before the payout ratio.

    The ratio picks its band from these float32 values, so a saved prediction and a fresh
    one always fall into the same band.
    """
    log_share = features[:, 0].astype(np.float64) + booster.predict(features)
    return np.asarray(PAYBACK[pool] / np.exp(log_share), dtype=np.float32)


def _target(pool: Pool, features: Float32Array, final_odds: Float32Array) -> np.ndarray:
    """Return how far the final log share lies from the base price."""
    return np.asarray(np.log(PAYBACK[pool] / final_odds) - features[:, 0])


def _sampled(
    features: Float32Array, final_odds: Float32Array, limit: int | None, seed: Sequence[int]
) -> tuple[Float32Array, Float32Array]:
    """Keep the priced rows, and at most ``limit`` of them in their original order."""
    kept = np.flatnonzero(np.isfinite(final_odds))
    if limit is not None and len(kept) > limit:
        chosen = np.random.default_rng(list(seed)).choice(len(kept), limit, replace=False)
        kept = kept[np.sort(chosen)]
    return features[kept], final_odds[kept]


def _joined(blocks: Sequence[tuple[int, Float32Array, IntArray]]) -> PoolRows:
    return PoolRows(
        races=np.array([race for race, _, _ in blocks], dtype=np.int64),
        offsets=offsets_of_sizes(np.array([len(places) for _, _, places in blocks])),
        features=np.concatenate([features for _, features, _ in blocks]),
        positions=np.concatenate([places for _, _, places in blocks]),
    )


__all__ = [
    "FEATURE_COLUMNS",
    "PAYBACK",
    "CombinationInputs",
    "OddsModel",
    "PoolRows",
    "PoolSettings",
    "base_prices",
    "blended_orders",
    "fit_odds_model",
    "market_orders",
    "pool_list",
    "pool_rows",
    "pool_stage_columns",
    "predict_odds",
    "quinella_log_shares",
    "row_weights",
    "stage_orders",
]
