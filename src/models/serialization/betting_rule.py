"""Define the ``betting_rule_values`` and ``betting_rule_evaluation`` formats (ADR-068).

The values of a purchase year are one manifest: both rules, the years behind them and the
identity of every input. The constants that the ADRs fixed are written next to them, so a
reader notices values that belong to other rules. This module converts and checks; the CLI
reads and writes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, cast

import pyarrow as pa

from models.betting import race_rule, race_tickets, rule_scale
from models.betting.fitted_rules import FittedRules, SidedCurves
from models.betting.race_rule import RuleValues, sided_rule, uniform_rule
from models.betting.race_tickets import SIDES
from models.betting.value_correction import ValueCurve
from models.dataset.combination_arrays import PAID_POOLS

VALUES_FORMAT: Final = "betting_rule_values"
VALUES_FORMAT_VERSION: Final = 1
EVALUATION_FORMAT: Final = "betting_rule_evaluation"
EVALUATION_FORMAT_VERSION: Final = 1
BETS_FILE: Final = "bets.parquet"
SPREAD_FILE: Final = "tickets.parquet"
BETS_SCHEMA: Final = pa.schema(
    [
        pa.field("seed", pa.int64(), nullable=False),
        pa.field("rule", pa.string(), nullable=False),
        pa.field("race_id", pa.string(), nullable=False),
        pa.field("pool", pa.string(), nullable=False),
        pa.field("horse_numbers", pa.list_(pa.int16()), nullable=False),
        pa.field("side", pa.string(), nullable=False),
        pa.field("probability", pa.float64(), nullable=False),
        pa.field("expected_payout", pa.float64(), nullable=False),
        pa.field("expected_value", pa.float64(), nullable=False),
        pa.field("corrected_value", pa.float64(), nullable=False),
        pa.field("fraction", pa.float64(), nullable=False),
        pa.field("stake_yen", pa.int64(), nullable=False),
        pa.field("receipt_yen", pa.int64(), nullable=False),
        pa.field("refunded", pa.bool_(), nullable=False),
    ]
)
SPREAD_SCHEMA: Final = pa.schema(
    [
        pa.field("race_id", pa.string(), nullable=False),
        pa.field("pool", pa.string(), nullable=False),
        pa.field("horse_numbers", pa.list_(pa.int16()), nullable=False),
        # One value per seed, in the order of the report's seeds.
        pa.field("probabilities", pa.list_(pa.float64()), nullable=False),
        pa.field("expected_payouts", pa.list_(pa.float64()), nullable=False),
        # Null where the seed's values leave the ticket out.
        pa.field("corrected_values", pa.list_(pa.float64()), nullable=False),
    ]
)
_KEYS = frozenset(
    {
        "format",
        "format_version",
        "purchase_year",
        "first_freeze_at",
        "inputs",
        "config",
        "constants",
        "sided_rule",
        "uniform_rule",
        "years",
        "fitted_races",
        "last_label_usable_after",
        "provenance",
    }
)
_INPUT_KEYS = frozenset({"seed", "datamart", "stage_predictions", "combination_odds"})
_RULE_KEYS = frozenset({"curves", "strength_floor", "scale_yen", "spending_yen"})
_CURVE_KEYS = frozenset({"intercept", "slope", "tickets"})


@dataclass(frozen=True)
class SavedRules:
    """Hold the values of one purchase year as the later commands use them."""

    purchase_year: int
    first_freeze_at: datetime
    sided: RuleValues
    uniform: RuleValues


def rule_constants() -> dict[str, object]:
    """Return every value that the ADRs fixed and the code holds."""
    return {
        "main_share": race_tickets.MAIN_SHARE,
        "rival_share": race_tickets.RIVAL_SHARE,
        "maximum_main_horses": race_tickets.MAXIMUM_MAIN_HORSES,
        "minimum_expected_value": race_rule.MINIMUM_EXPECTED_VALUE,
        "maximum_candidates": race_rule.MAXIMUM_CANDIDATES,
        "stake_unit_yen": race_rule.STAKE_UNIT_YEN,
        "race_limit_yen": race_rule.RACE_LIMIT_YEN,
        "year_limit_yen": race_rule.YEAR_LIMIT_YEN,
        "sided_minimum_probability": race_rule.SIDED_MINIMUM_PROBABILITY,
        "sided_floors": dict(zip(SIDES, race_rule.SIDED_FLOORS, strict=True)),
        "uniform_floor": race_rule.UNIFORM_FLOOR,
        "uniform_races_per_year": rule_scale.UNIFORM_RACES_PER_YEAR,
        "uniform_yearly_spending_yen": rule_scale.UNIFORM_YEARLY_SPENDING_YEN,
    }


def build_values_manifest(
    fitted: FittedRules,
    *,
    purchase_year: int,
    first_freeze_at: datetime,
    inputs: Mapping[str, object],
    config: Mapping[str, object],
    provenance: Mapping[str, object],
) -> dict[str, object]:
    """Return the manifest of one purchase year's values; it holds no recovery rate."""
    return {
        "format": VALUES_FORMAT,
        "format_version": VALUES_FORMAT_VERSION,
        "purchase_year": purchase_year,
        "first_freeze_at": first_freeze_at.isoformat(),
        "inputs": dict(inputs),
        "config": dict(config),
        "constants": rule_constants(),
        "sided_rule": {
            "curves": _sided_record(fitted.sided.curves),
            "strength_floor": fitted.sided.strength_floor,
            "scale_yen": fitted.sided.scale_yen,
            "spending_yen": _by_year(fitted.sided_spending),
        },
        "uniform_rule": {
            "curves": {pool: _curve_record(fitted.uniform.curves[pool][0]) for pool in PAID_POOLS},
            "strength_floor": fitted.uniform.strength_floor,
            "scale_yen": fitted.uniform.scale_yen,
            "spending_yen": _by_year(fitted.uniform_spending),
        },
        "years": [
            {
                "year": year.year,
                "sided_curves": _sided_record(year.sided_curves),
                "uniform_curves": {
                    pool: _curve_record(year.uniform_curves[pool]) for pool in PAID_POOLS
                },
                "counts": dict(year.counts),
            }
            for year in fitted.years
        ],
        "fitted_races": fitted.fitted_races,
        "last_label_usable_after": fitted.last_label_usable_after.isoformat(),
        "provenance": dict(provenance),
    }


def check_values_manifest(manifest: object) -> tuple[dict[str, object], SavedRules]:
    """Return a parsed manifest and its rules after checking both.

    Raises:
        ValueError: If the format, a key, a constant or a value differs from what this code
            would write.
    """
    if not isinstance(manifest, dict) or set(manifest) != _KEYS:
        raise ValueError("betting rule values have missing or unsupported keys")
    if manifest["format"] != VALUES_FORMAT or manifest["format_version"] != VALUES_FORMAT_VERSION:
        raise ValueError("unsupported betting rule values format")
    if manifest["constants"] != rule_constants():
        raise ValueError("the betting rule values were fitted for other constants")
    inputs = manifest["inputs"]
    if not isinstance(inputs, dict) or set(inputs) != _INPUT_KEYS:
        raise ValueError("betting rule values must name their inputs")
    sided, uniform = (_rule(manifest[name], name) for name in ("sided_rule", "uniform_rule"))
    if sided["strength_floor"] != 0:
        raise ValueError("the sided rule has no race floor")
    first_freeze_at = datetime.fromisoformat(cast(str, manifest["first_freeze_at"]))
    if first_freeze_at.utcoffset() is None:
        raise ValueError("first_freeze_at must have a time zone")
    sided_curves = cast(Mapping[str, Mapping[str, object]], sided["curves"])
    if any(set(sided_curves[pool]) != set(SIDES) for pool in PAID_POOLS):
        raise ValueError("the sided rule needs one curve per side")
    uniform_curves = cast(Mapping[str, object], uniform["curves"])
    return manifest, SavedRules(
        purchase_year=cast(int, manifest["purchase_year"]),
        first_freeze_at=first_freeze_at,
        sided=sided_rule(
            {
                pool: (
                    _curve(sided_curves[pool][SIDES[0]]),
                    _curve(sided_curves[pool][SIDES[1]]),
                )
                for pool in PAID_POOLS
            },
            cast(int, sided["scale_yen"]),
        ),
        uniform=uniform_rule(
            {pool: _curve(uniform_curves[pool]) for pool in PAID_POOLS},
            cast(float, uniform["strength_floor"]),
            cast(int, uniform["scale_yen"]),
        ),
    )


def training_seed(stage_config: Mapping[str, object], odds_config: Mapping[str, object]) -> int:
    """Return the one seed that trained all seven boosters.

    Raises:
        ValueError: If two boosters used different seeds.
    """
    seeds = {
        cast(Mapping[str, Mapping[str, object]], config[name])["lightgbm"]["seed"]
        for config, names in ((stage_config, _STAGE_TREES), (odds_config, _ODDS_TREES))
        for name in names
    }
    (seed, *others) = seeds
    if others or isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("all boosters must be trained with one integer seed")
    return seed


def model_definition(
    stage_config: Mapping[str, object], odds_config: Mapping[str, object]
) -> dict[str, object]:
    """Return what defines the models apart from the seed: trees, windows and first years.

    Paths, digests, the last predicted year and an optional older-quote version do not
    change a model, so runs that differ in them still share one definition.
    """
    result: dict[str, object] = {
        **{name: stage_config[name] for name in _STAGE_YEARS},
        **{name: odds_config[name] for name in _ODDS_WINDOWS},
    }
    for config, names in ((stage_config, _STAGE_TREES), (odds_config, _ODDS_TREES)):
        for name in names:
            tree = dict(cast(Mapping[str, object], config[name]))
            parameters = cast(Mapping[str, object], tree["lightgbm"])
            tree["lightgbm"] = {key: parameters[key] for key in parameters if key != "seed"}
            result[name] = tree
    return result


_STAGE_TREES = ("winner", "final_win_odds", "second", "third")
_ODDS_TREES = ("quinella", "wide", "trio")
_STAGE_YEARS = ("winner_train_start_year", "winner_first_year", "stage_first_year")
_ODDS_WINDOWS = ("training_years", "payout_ratio_bands", "trio_blend_years")


def _by_year(values: Mapping[int, int]) -> dict[str, int]:
    return {str(year): values[year] for year in sorted(values)}


def _curve_record(curve: ValueCurve) -> dict[str, object]:
    return {"intercept": curve.intercept, "slope": curve.slope, "tickets": curve.tickets}


def _sided_record(curves: SidedCurves) -> dict[str, dict[str, object]]:
    return {
        pool: {side: _curve_record(curve) for side, curve in zip(SIDES, curves[pool], strict=True)}
        for pool in PAID_POOLS
    }


def _rule(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, dict) or set(value) != _RULE_KEYS:
        raise ValueError(f"{name} has missing or unsupported keys")
    if not isinstance(value["curves"], dict) or set(value["curves"]) != set(PAID_POOLS):
        raise ValueError(f"{name} needs curves for every pool")
    if isinstance(value["scale_yen"], bool) or not isinstance(value["scale_yen"], int):
        raise ValueError(f"{name} needs an integer scale_yen")
    return value


def _curve(value: object) -> ValueCurve:
    if not isinstance(value, dict) or set(value) != _CURVE_KEYS:
        raise ValueError("a value curve has missing or unsupported keys")
    return ValueCurve(float(value["intercept"]), float(value["slope"]), int(value["tickets"]))


def rows_table(rows: Sequence[Mapping[str, object]], schema: pa.Schema) -> pa.Table:
    """Return report rows as a table that must have the given schema without missing values."""
    table = pa.Table.from_pylist([dict(row) for row in rows], schema=schema)
    if any(table[field.name].null_count for field in schema):
        raise ValueError("a report row misses a value")
    return table


__all__ = [
    "BETS_FILE",
    "BETS_SCHEMA",
    "EVALUATION_FORMAT",
    "EVALUATION_FORMAT_VERSION",
    "SPREAD_FILE",
    "SPREAD_SCHEMA",
    "VALUES_FORMAT",
    "VALUES_FORMAT_VERSION",
    "SavedRules",
    "build_values_manifest",
    "check_values_manifest",
    "model_definition",
    "rows_table",
    "rule_constants",
    "training_seed",
]
