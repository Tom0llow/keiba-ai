"""Tests for the columns that an artifact must not miss, one booster at a time."""

from typing import cast

import pytest

from models.backends.lightgbm_stages import NativeStageBooster, StageBooster
from models.dataset.combination_arrays import POOLS, Pool
from models.experiments import stage_final_fit
from models.experiments.combination_odds import HORSE_COLUMNS, RACE_COLUMNS, OddsModel
from models.experiments.stage_final_fit import find_required_columns
from models.experiments.stage_models import (
    WINNER_CONTEXT_COLUMNS,
    PlaceModels,
    WinnerModel,
)
from models.market.payout_ratio import PayoutRatio

COLUMNS = ("a", "b", "c", "d", *HORSE_COLUMNS, *RACE_COLUMNS)
BOOSTERS = ("winner", "final_win_odds", "second", "third", *POOLS)


def _models() -> tuple[WinnerModel, PlaceModels, dict[Pool, OddsModel], dict[str, StageBooster]]:
    boosters = {
        name: StageBooster(cast(NativeStageBooster, object()), number)
        for number, name in enumerate(BOOSTERS, 1)
    }
    winner = WinnerModel(1.0, (1.0, 0.0), boosters["winner"], boosters["final_win_odds"], COLUMNS)
    places = PlaceModels(
        (1.0, 0.0, 0.0), 1.0, 1.0, 1.0, 1.0, boosters["second"], boosters["third"], COLUMNS
    )
    ratio = PayoutRatio((), (1.0,), (1,))
    odds = {pool: OddsModel(pool, boosters[pool], ratio, 1, 1) for pool in POOLS}
    return winner, places, odds, boosters


@pytest.mark.parametrize(
    ("name", "column", "expected"),
    [
        ("winner", 0, "a"),
        ("final_win_odds", 1, "b"),
        ("second", 2, "c"),
        ("third", 3, "d"),
        # Three prices, then three shares and the horse columns of the first horse.
        ("quinella", 6, HORSE_COLUMNS[0]),
        ("wide", 25, RACE_COLUMNS[-1]),
        ("trio", 34, RACE_COLUMNS[-1]),
    ],
)
def test_a_split_of_any_booster_makes_its_column_required(
    monkeypatch: pytest.MonkeyPatch, name: str, column: int, expected: str
) -> None:
    winner, places, odds, boosters = _models()
    widths = dict.fromkeys(BOOSTERS, len(COLUMNS))
    widths.update(second=len(COLUMNS) + WINNER_CONTEXT_COLUMNS, quinella=26, wide=26, trio=35)
    by_booster = {id(booster): key for key, booster in boosters.items()}
    monkeypatch.setattr(
        stage_final_fit, "booster_features", lambda booster: widths[by_booster[id(booster)]]
    )
    monkeypatch.setattr(
        stage_final_fit,
        "columns_without_missing_branch",
        lambda booster: (column,) if by_booster[id(booster)] == name else (),
    )
    assert find_required_columns(winner, places, odds) == (expected,)
    # A column that no stage input holds cannot be missing from one.
    monkeypatch.setattr(
        stage_final_fit,
        "columns_without_missing_branch",
        lambda booster: {"trio": (0, 4, 28), "second": (len(COLUMNS),)}.get(
            by_booster[id(booster)], ()
        ),
    )
    assert find_required_columns(winner, places, odds) == ()
    widths[name] += 1
    with pytest.raises(ValueError, match="another number of columns"):
        find_required_columns(winner, places, odds)
