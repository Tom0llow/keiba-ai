"""Join small synthetic races with stage predictions and combination odds, without training."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime

import numpy as np

from models.dataset.combination_arrays import POOLS, CombinationOutcomes, combination_count
from models.dataset.stage_arrays import offsets_of_sizes
from models.experiments.combination_odds import FEATURE_COLUMNS, CombinationInputs
from models.experiments.odds_source import OddsSource
from models.probability.conditional_logit import race_log_softmax
from models.serialization.combination_arrays import (
    combination_outcomes_from_table,
    quinella_quotes_from_table,
)
from models.serialization.combination_odds_predictions import (
    CombinationOddsPredictions,
    OddsFold,
)
from models.serialization.stage_predictions import StagePredictions
from tests.stage_fixtures import (
    FEATURES,
    StageWorld,
    combination_table,
    quinella_table,
    usable_after,
)

WORLD_COLUMNS = tuple(dict.fromkeys((*FEATURES, *FEATURE_COLUMNS)))


def exponents_of(year: int) -> tuple[float, float]:
    """Return market exponents that no two years share."""
    return 0.9 + (year - 2014) / 50, 0.8 - (year - 2014) / 40


def with_older_quotes(world: StageWorld) -> StageWorld:
    """Return the same races as an earlier, flatter win market showed them."""
    inputs = world.inputs
    features = inputs.features.copy()
    share = np.exp(0.7 * inputs.column("m5_lq"))
    share /= np.repeat(np.add.reduceat(share, inputs.offsets[:-1]), inputs.sizes)
    features[:, inputs.feature_names.index("m5_lq")] = np.log(share)
    features[:, inputs.feature_names.index("m5_o")] = 0.8 / share
    return replace(world, inputs=replace(inputs, features=features))


def synthetic_predictions(world: StageWorld, first_place_year: int) -> StagePredictions:
    """Return predictions that read the hidden strength a little, as a trained model would."""
    inputs = world.inputs
    share = inputs.column("m5_lq")
    log_win = race_log_softmax(share + 0.6 * inputs.column("ug"), inputs.offsets)
    placed = np.repeat(inputs.years >= first_place_year, inputs.sizes)
    second: list[np.ndarray | None] = []
    for race, year in enumerate(inputs.years.tolist()):
        if year < first_place_year:
            second.append(None)
            continue
        strength = log_win[inputs.offsets[race] : inputs.offsets[race + 1]]
        size = len(strength)
        # The score depends on who won, so swapping winner and candidate changes it.
        table = 0.8 * strength + 0.02 * np.arange(size)[:, None] * np.arange(size)
        second.append(np.where(np.eye(size, dtype=np.bool_), np.nan, table).astype(np.float32))
    return StagePredictions(
        race_ids=inputs.race_ids,
        years=inputs.years,
        offsets=inputs.offsets,
        horse_ids=inputs.horse_ids,
        horse_numbers=inputs.horse_numbers,
        log_market_share=share,
        log_win=log_win,
        final_win_odds=inputs.column("m5_o") * 1.05,
        win=np.where(placed, np.exp(log_win), np.nan),
        third_scores=np.where(placed, 0.7 * log_win, np.nan),
        second_scores=tuple(second),
    )


def combination_inputs(world: StageWorld, first_place_year: int) -> CombinationInputs:
    """Return everything known at freeze about the races of a world."""
    races = range(len(world.inputs.race_ids))
    quotes = quinella_quotes_from_table(
        quinella_table(world, races), world.inputs.race_ids, world.inputs.sizes
    )
    exponents = {year: exponents_of(year) for year in set(world.inputs.years.tolist())}
    return CombinationInputs(
        world.inputs, synthetic_predictions(world, first_place_year), quotes, exponents
    )


def outcomes_of(world: StageWorld, races: int | None = None) -> CombinationOutcomes:
    """Return the results of the leading races of a world, or of all of them."""
    count = len(world.inputs.race_ids) if races is None else races
    return combination_outcomes_from_table(
        combination_table(world, range(count)),
        world.inputs.race_ids[:count],
        world.inputs.sizes[:count],
    )


def predicted_source(
    world: StageWorld,
    folds: Mapping[int, OddsFold],
    *,
    first_place_year: int = 2014,
    scale: float = 1.0,
) -> OddsSource:
    """Predict the true final odds times a factor that differs by combination.

    The races with eight runners or more have a prediction, as in the real format.
    """
    outcomes = outcomes_of(world)
    large = np.flatnonzero(world.inputs.sizes >= 8).tolist()
    predictions = CombinationOddsPredictions(
        race_ids=tuple(world.inputs.race_ids[race] for race in large),
        years=world.inputs.years[large],
        horse_numbers=tuple(
            world.inputs.horse_numbers[world.inputs.offsets[r] : world.inputs.offsets[r + 1]]
            for r in large
        ),
        odds={
            pool: tuple(
                (
                    np.nan_to_num(outcomes.final_odds[pool][race], nan=30.0)
                    * scale
                    * np.linspace(0.9, 1.3, combination_count(pool, int(world.inputs.sizes[race])))
                ).astype(np.float32)
                for race in large
            )
            for pool in POOLS
        },
    )
    return OddsSource(combination_inputs(world, first_place_year), predictions, folds)


def usable_times(world: StageWorld, races: int) -> tuple[datetime, ...]:
    """Return when the results of the leading races become usable."""
    return tuple(usable_after(name) for name in world.inputs.race_ids[:races])


def subset(world: StageWorld, races: list[int]) -> StageWorld:
    """Return some races of a world, in their order."""
    inputs = world.inputs
    rows = np.concatenate([np.arange(inputs.offsets[r], inputs.offsets[r + 1]) for r in races])
    return StageWorld(
        type(inputs)(
            race_ids=tuple(inputs.race_ids[race] for race in races),
            years=inputs.years[races],
            freeze_at=tuple(inputs.freeze_at[race] for race in races),
            offsets=offsets_of_sizes(inputs.sizes[races]),
            horse_ids=tuple(inputs.horse_ids[row] for row in rows.tolist()),
            horse_numbers=inputs.horse_numbers[rows],
            features=inputs.features[rows],
            feature_names=inputs.feature_names,
        ),
        world.finish[rows],
        world.final_odds[rows],
    )
