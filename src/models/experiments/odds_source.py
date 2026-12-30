"""Finish the saved predictions of one race: its probabilities and expected payouts.

The odds evaluation (ADR-064) and the betting rule (ADR-061, ADR-063) read the same values
from here. Nothing in this module receives a result.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

import numpy as np

from models.betting.race_tickets import RaceTickets
from models.dataset.combination_arrays import PAID_POOLS, POOLS, PaidPool
from models.dataset.stage_arrays import MINIMUM_STAGE_RUNNERS, FloatArray
from models.experiments.combination_odds import CombinationInputs, blended_orders, pool_list
from models.serialization.combination_odds_predictions import (
    CombinationOddsPredictions,
    OddsFold,
)

WIN_ODDS_COLUMN: Final = "m5_o"


@dataclass(frozen=True)
class OddsSource:
    """Hold one version of the freeze-time odds with everything predicted from it.

    ``inputs`` has the freeze-time win odds as a column. ``folds`` holds the constants of
    every purchase year in ``inputs``.
    """

    inputs: CombinationInputs
    predictions: CombinationOddsPredictions
    folds: Mapping[int, OddsFold]


def predicted_places(source: OddsSource, years: Sequence[int]) -> dict[int, int]:
    """Return the position in the odds predictions of every race that has one.

    Raises:
        ValueError: If the source does not cover exactly the given years, a race with eight
            runners or more has no prediction, or no race has that many.
    """
    stage, predictions = source.inputs.stage, source.predictions
    if set(stage.years.tolist()) != set(years) or set(years) - set(source.folds):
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


def expected_payouts(source: OddsSource, race: int, index: int) -> dict[PaidPool, FloatArray]:
    """Return what every ticket of one race is expected to pay per yen when it wins.

    A win ticket takes the lower of the freeze-time and the predicted final odds; the other
    pools take the predicted odds times the payout ratio (ADR-061, ADR-064).
    """
    rows = source.inputs.rows(race)
    ratios = source.folds[int(source.inputs.stage.years[race])].payout_ratios
    result: dict[PaidPool, FloatArray] = {
        "win": np.minimum(
            _quoted_win_odds(source, rows),
            source.inputs.predictions.final_win_odds[rows],
        )
    }
    for pool in POOLS:
        raw = source.predictions.odds[pool][index].astype(np.float64)
        result[pool] = ratios[pool].apply(raw)
    return result


def expected_trio_payouts(source: OddsSource, race: int, index: int) -> FloatArray:
    """Return the expected payout of every trio, which the trio market blend reads."""
    ratio = source.folds[int(source.inputs.stage.years[race])].payout_ratios["trio"]
    return ratio.apply(source.predictions.odds["trio"][index].astype(np.float64))


def race_tickets(source: OddsSource, race: int, index: int) -> RaceTickets:
    """Return every ticket of one race with its blended probability and expected payout.

    Raises:
        ValueError: If the purchase year has no trio blend.
    """
    blend = source.folds[int(source.inputs.stage.years[race])].trio_blend
    if blend is None:
        raise ValueError("the purchase year has no trio market blend")
    rows = source.inputs.rows(race)
    payouts = expected_payouts(source, race, index)
    orders = blended_orders(source.inputs, race, payouts["trio"], blend)
    probabilities = [orders.trifecta.sum(axis=(1, 2)), *(pool_list(orders, pool) for pool in POOLS)]
    return RaceTickets(
        horse_numbers=source.inputs.stage.horse_numbers[rows],
        trifecta=orders.trifecta,
        quoted_win_odds=_quoted_win_odds(source, rows),
        probabilities=np.concatenate(probabilities),
        expected_payouts=np.concatenate([payouts[pool] for pool in PAID_POOLS]),
    )


def _quoted_win_odds(source: OddsSource, rows: slice) -> FloatArray:
    stage = source.inputs.stage
    # Converting the whole column once per race would dominate a run over many years.
    return stage.features[rows, stage.feature_names.index(WIN_ODDS_COLUMN)].astype(np.float64)


def quinella_is_complete(source: OddsSource, race: int) -> bool:
    """Return whether every pair of runners had quinella odds at freeze.

    The models never saw a missing pair, so a race without one has no valid prediction
    (ADR-064).
    """
    return bool(np.all(np.isfinite(source.inputs.quinella.odds[race])))


__all__ = [
    "WIN_ODDS_COLUMN",
    "OddsSource",
    "expected_payouts",
    "expected_trio_payouts",
    "predicted_places",
    "quinella_is_complete",
    "race_tickets",
]
