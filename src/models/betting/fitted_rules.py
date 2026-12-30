"""Hold the fitted values of both betting rules and the years behind them (ADR-068)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from models.betting.race_rule import RuleValues
from models.betting.value_correction import ValueCurve
from models.dataset.combination_arrays import PaidPool

type SidedCurves = Mapping[PaidPool, tuple[ValueCurve, ValueCurve]]
type UniformCurves = Mapping[PaidPool, ValueCurve]


@dataclass(frozen=True)
class YearlyFit:
    """Describe one allocated year: its curves and how many races took which way."""

    year: int
    sided_curves: SidedCurves
    uniform_curves: UniformCurves
    counts: Mapping[str, int]


@dataclass(frozen=True)
class FittedRules:
    """Hold the values of both rules for one purchase year and how they came about."""

    sided: RuleValues
    uniform: RuleValues
    years: tuple[YearlyFit, ...]
    sided_spending: Mapping[int, int]
    uniform_spending: Mapping[int, int]
    fitted_races: int
    last_label_usable_after: datetime


__all__ = ["FittedRules", "SidedCurves", "UniformCurves", "YearlyFit"]
