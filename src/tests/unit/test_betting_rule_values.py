"""Tests for the saved rule values and for what makes two training runs the same models."""

import copy
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from models.betting.fitted_rules import FittedRules
from models.betting.race_rule import sided_rule, uniform_rule
from models.dataset.combination_arrays import PAID_POOLS
from models.serialization.betting_rule import (
    BETS_SCHEMA,
    build_values_manifest,
    check_values_manifest,
    model_definition,
    rows_table,
    training_seed,
)
from tests.rule_fixtures import curve

STAGE_TREES = ("winner", "final_win_odds", "second", "third")
ODDS_TREES = ("quinella", "wide", "trio")
type Config = dict[str, Any]


def _tree(**extra: object) -> Config:
    return {
        "lightgbm": {"learning_rate": 0.1, "num_leaves": 7, "seed": 5},
        "num_boost_round": 100,
        "early_stopping_rounds": 10,
        **extra,
    }


def _configs() -> tuple[Config, Config]:
    """Return the settings that the manifests of both predictions record."""
    stage: Config = {
        "datamart_path": "a",
        "datamart_manifest_sha256": "1",
        "delayed_datamart_path": None,
        "delayed_datamart_manifest_sha256": None,
        "delayed_quote_cutoff_minutes": 10,
        "winner_train_start_year": 2005,
        "winner_first_year": 2010,
        "stage_first_year": 2014,
        "last_year": 2026,
        **{name: _tree() for name in STAGE_TREES},
    }
    odds: Config = {
        "stage_predictions_path": "b",
        "stage_predictions_manifest_sha256": "2",
        "datamart_path": "a",
        "datamart_manifest_sha256": "1",
        "delayed_datamart_path": None,
        "delayed_datamart_manifest_sha256": None,
        "last_year": 2026,
        "training_years": 4,
        "payout_ratio_bands": 6,
        "trio_blend_years": 3,
        **{name: _tree(max_rows_per_year=None) for name in ODDS_TREES},
    }
    return stage, odds


def test_seeds_paths_and_an_older_version_do_not_change_the_definition() -> None:
    expected = model_definition(*_configs())
    stage, odds = _configs()
    for config, names in ((stage, STAGE_TREES), (odds, ODDS_TREES)):
        config["delayed_datamart_path"], config["delayed_datamart_manifest_sha256"] = "late", "3"
        config["last_year"] = 2025
        for name in names:
            config[name]["lightgbm"]["seed"] = 6
    odds["stage_predictions_path"], odds["stage_predictions_manifest_sha256"] = "c", "4"
    assert model_definition(stage, odds) == expected
    assert training_seed(stage, odds) == 6


def test_every_part_of_the_models_belongs_to_the_definition() -> None:
    expected = model_definition(*_configs())
    changes: list[tuple[int, tuple[str, ...]]] = [
        *((0, (name,)) for name in ("winner_train_start_year", "winner_first_year")),
        (0, ("stage_first_year",)),
        *((1, (name,)) for name in ("training_years", "payout_ratio_bands", "trio_blend_years")),
        *(
            (side, (name, *path))
            for side, names in ((0, STAGE_TREES), (1, ODDS_TREES))
            for name in names
            for path in (
                ("lightgbm", "learning_rate"),
                ("lightgbm", "num_leaves"),
                ("num_boost_round",),
                ("early_stopping_rounds",),
            )
        ),
        *((1, (name, "max_rows_per_year")) for name in ODDS_TREES),
    ]
    for side, path in changes:
        configs = _configs()
        target = configs[side]
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = 1
        assert model_definition(*configs) != expected, path


@pytest.mark.parametrize(
    ("side", "name"), [(0, name) for name in STAGE_TREES] + [(1, name) for name in ODDS_TREES]
)
def test_all_seven_boosters_need_the_same_seed(side: int, name: str) -> None:
    configs = _configs()
    assert training_seed(*configs) == 5
    configs[side][name]["lightgbm"]["seed"] = 6
    with pytest.raises(ValueError, match="one integer seed"):
        training_seed(*configs)


def _manifest() -> Config:
    main, cover = curve(-0.05, 0.8), curve(-0.03, 0.6)
    fitted = FittedRules(
        sided=sided_rule({pool: (main, cover) for pool in PAID_POOLS}, 4_000),
        uniform=uniform_rule({pool: main for pool in PAID_POOLS}, 0.04, 9_000),
        years=(),
        sided_spending={2025: 90_000},
        uniform_spending={2025: 80_000},
        fitted_races=10,
        last_label_usable_after=datetime(2026, 1, 3, tzinfo=UTC),
    )
    return build_values_manifest(
        fitted,
        purchase_year=2026,
        first_freeze_at=datetime(2026, 1, 4, tzinfo=UTC),
        inputs=dict.fromkeys(("seed", "datamart", "stage_predictions", "combination_odds")),
        config={},
        provenance={},
    )


def test_values_survive_the_manifest() -> None:
    _, rules = check_values_manifest(_manifest())
    assert (rules.purchase_year, rules.first_freeze_at) == (2026, datetime(2026, 1, 4, tzinfo=UTC))
    assert rules.sided.curves["trio"] == (curve(-0.05, 0.8), curve(-0.03, 0.6))
    assert (rules.sided.scale_yen, rules.sided.strength_floor) == (4_000, 0)
    assert rules.uniform.curves["wide"] == (curve(-0.05, 0.8),) * 2
    assert (rules.uniform.scale_yen, rules.uniform.strength_floor) == (9_000, 0.04)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda m: m.update(extra=1), "missing or unsupported keys"),
        (lambda m: m.update(format_version=2), "unsupported betting rule values format"),
        (lambda m: m["constants"].update(race_limit_yen=6_000), "other constants"),
        (lambda m: m["constants"].pop("uniform_floor"), "other constants"),
        (lambda m: m["inputs"].pop("seed"), "must name their inputs"),
        (lambda m: m["sided_rule"].update(strength_floor=0.1), "no race floor"),
        (lambda m: m["sided_rule"]["curves"]["win"].pop("cover"), "one curve per side"),
        (lambda m: m["uniform_rule"]["curves"].pop("win"), "curves for every pool"),
        (lambda m: m["uniform_rule"].update(scale_yen=1.5), "integer scale_yen"),
        (lambda m: m["uniform_rule"]["curves"]["win"].pop("slope"), "value curve has missing"),
        (lambda m: m.update(first_freeze_at="2026-01-04T00:00:00"), "time zone"),
    ],
)
def test_changed_values_are_rejected(change: Callable[[Config], object], message: str) -> None:
    manifest = copy.deepcopy(_manifest())
    change(manifest)
    with pytest.raises(ValueError, match=message):
        check_values_manifest(manifest)


def test_report_rows_must_be_complete() -> None:
    row = {
        "seed": 1,
        "rule": "adr063",
        "race_id": "r",
        "pool": "win",
        "horse_numbers": [3],
        "side": "main",
        "probability": 0.5,
        "expected_payout": 3.0,
        "expected_value": 1.5,
        "corrected_value": 1.3,
        "fraction": 0.1,
        "stake_yen": 100,
        "receipt_yen": 0,
        "refunded": False,
    }
    assert rows_table([row], BETS_SCHEMA).to_pylist() == [row]
    assert rows_table([], BETS_SCHEMA).num_rows == 0
    with pytest.raises(ValueError, match="misses a value"):
        rows_table([{**row, "side": None}], BETS_SCHEMA)
