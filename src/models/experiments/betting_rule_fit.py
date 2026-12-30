"""Fit the values of both betting rules for one purchase year (ADR-061, ADR-063, ADR-068).

Payouts of earlier years enter the value curves only. The money scale and the race floor
depend on how much the rule would have staked, never on what it won, and nothing here
calculates or returns a recovery rate. The results of the purchase year are not accepted.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from models.betting.fitted_rules import FittedRules, UniformCurves, YearlyFit
from models.betting.policy import JST
from models.betting.race_rule import SIDED_MINIMUM_PROBABILITY as _MINIMUM_PROBABILITY
from models.betting.race_rule import (
    RuleValues,
    allocate_race,
    sided_rule,
    uniform_rule,
    valued_tickets,
)
from models.betting.race_tickets import COVER_SIDE, MAIN_SIDE, RaceTickets
from models.betting.rule_scale import (
    sided_scale,
    uniform_scale,
    uniform_strength_floor,
    yearly_spending,
)
from models.betting.ticket_returns import TicketReturns, settle_race
from models.betting.value_correction import ValueCurve, fit_value_curve
from models.dataset.combination_arrays import PAID_POOLS, CombinationOutcomes, PaidPool
from models.dataset.stage_arrays import BoolArray, FloatArray, IntArray
from models.experiments.odds_source import (
    OddsSource,
    predicted_places,
    quinella_is_complete,
    race_tickets,
)


@dataclass(frozen=True)
class RuleFitSettings:
    """Hold the purchase year and the years its values rest on.

    Curves use the results from ``first_fit_year`` on. The scale and the floor use the
    ``scale_years`` years before the purchase year, each with the curves of its own past.
    """

    purchase_year: int
    first_fit_year: int
    scale_years: int

    def __post_init__(self) -> None:
        """Require a year of results before the first allocated year."""
        if self.scale_years < 1:
            raise ValueError("scale_years must be a positive integer")
        if self.first_fit_year >= self.purchase_year - self.scale_years:
            raise ValueError("first_fit_year must precede the years that fix the scale")

    @property
    def allocated_years(self) -> range:
        """Return the years whose stakes fix the scale and the floor."""
        return range(self.purchase_year - self.scale_years, self.purchase_year)


@dataclass(frozen=True)
class RaceResults:
    """Hold the results of the races of one source, in the same order.

    ``started`` has one mark per runner.
    """

    outcomes: CombinationOutcomes
    started: BoolArray
    label_usable_after: tuple[datetime, ...]


@dataclass
class _PastTickets:
    """Collect the settled tickets that can fit a curve, race by race."""

    usable_after: list[datetime] = field(default_factory=list)
    rows: list[FloatArray] = field(default_factory=list)

    def add(self, tickets: RaceTickets, settlement: TicketReturns, usable_after: datetime) -> None:
        """Add the valued tickets of one race that were not refunded."""
        chosen = np.flatnonzero(valued_tickets(tickets) & ~settlement.refunded)
        self.usable_after.append(usable_after)
        self.rows.append(
            np.stack(
                (
                    tickets.layout.pools[chosen].astype(np.float64),
                    tickets.sides[chosen].astype(np.float64),
                    tickets.probabilities[chosen],
                    tickets.expected_values[chosen],
                    tickets.expected_payouts[chosen],
                    settlement.returns[chosen],
                )
            )
        )

    def before(self, first_freeze_at: datetime) -> tuple[FloatArray, IntArray]:
        """Return the tickets of the races whose results were usable, and those races.

        A result becomes usable days after its race, so no race of the year that opens with
        this freeze, or of a later one, can be among them.
        """
        races = np.flatnonzero([usable < first_freeze_at for usable in self.usable_after])
        if not len(races):
            raise ValueError(f"no result is usable before {first_freeze_at.isoformat()}")
        return np.concatenate([self.rows[race] for race in races.tolist()], axis=1), races


def fit_rule_values(
    source: OddsSource,
    results: RaceResults,
    first_freeze_at: datetime,
    settings: RuleFitSettings,
) -> FittedRules:
    """Fit the values of both rules for ``settings.purchase_year``.

    Args:
        source: Out-of-sample predictions of every year from ``first_fit_year`` to the year
            before the purchase year.
        results: The results of the same races.
        first_freeze_at: The first freeze of the purchase year. Later results stay unused.
        settings: The years.

    Raises:
        ValueError: If the source covers other years, the results other races, the first
            freeze lies in another year, or the past tickets do not determine a value.
    """
    if first_freeze_at.utcoffset() is None:
        raise ValueError("first_freeze_at must have a time zone")
    if first_freeze_at.astimezone(JST).year != settings.purchase_year:
        raise ValueError("first_freeze_at must lie in the purchase year")
    years = range(settings.first_fit_year, settings.purchase_year)
    places = predicted_places(source, years)
    stage = source.inputs.stage
    if (
        results.outcomes.race_ids != stage.race_ids
        or results.started.shape != stage.horse_numbers.shape
        or len(results.label_usable_after) != len(stage.race_ids)
    ):
        raise ValueError("results do not match the predicted races")
    past = _PastTickets()
    fits: list[YearlyFit] = []
    sided_shares: dict[int, list[FloatArray]] = {}
    uniform_shares: dict[int, list[FloatArray]] = {}
    for year in years:
        counts: Counter[str] = Counter()
        rules: tuple[RuleValues, RuleValues] | None = None
        if year in settings.allocated_years:
            races_of_year = np.flatnonzero(stage.years == year).tolist()
            opening = min(stage.freeze_at[race] for race in races_of_year)
            sided, uniform = _curves(past.before(opening)[0])
            # The shares do not depend on the scale and the floor, which follow from them.
            rules = sided_rule(sided, 1), uniform_rule(uniform, 0.0, 1)
            sided_shares[year], uniform_shares[year] = [], []
        for race, index in places.items():
            if stage.years[race] != year:
                continue
            if not quinella_is_complete(source, race):
                counts["quinella_price_missing"] += 1
                continue
            tickets = race_tickets(source, race, index)
            counts["races"] += 1
            if rules is not None:
                for rule, shares, name in zip(
                    rules,
                    (sided_shares[year], uniform_shares[year]),
                    ("sided", "uniform"),
                    strict=True,
                ):
                    _allocate(tickets, rule, shares, counts, name)
            payouts = {pool: results.outcomes.payouts[pool][race] for pool in PAID_POOLS}
            settled = {pool: values for pool, values in payouts.items() if values is not None}
            if len(settled) != len(PAID_POOLS):
                counts["not_settled"] += 1
                continue
            settlement = settle_race(settled, results.started[source.inputs.rows(race)])
            past.add(tickets, settlement, results.label_usable_after[race])
        if rules is not None:
            fits.append(YearlyFit(year, sided, uniform, dict(sorted(counts.items()))))
    table, used = past.before(first_freeze_at)
    sided, uniform = _curves(table)
    floor = uniform_strength_floor(uniform_shares)
    strong = {
        year: [race for race in races if float(race.sum()) >= floor]
        for year, races in uniform_shares.items()
    }
    sided_yen, uniform_yen = sided_scale(sided_shares), uniform_scale(strong)
    return FittedRules(
        sided=sided_rule(sided, sided_yen),
        uniform=uniform_rule(uniform, floor, uniform_yen),
        years=tuple(fits),
        sided_spending=yearly_spending(sided_shares, sided_yen),
        uniform_spending=yearly_spending(strong, uniform_yen),
        fitted_races=len(used),
        last_label_usable_after=max(past.usable_after[race] for race in used.tolist()),
    )


def _allocate(
    tickets: RaceTickets,
    rule: RuleValues,
    shares: list[FloatArray],
    counts: Counter[str],
    name: str,
) -> None:
    """Add the shares of one race; a race that cannot be solved buys nothing."""
    try:
        allocation = allocate_race(tickets, rule)
    except RuntimeError:
        counts[f"{name}_not_solved"] += 1
        return
    if len(allocation.tickets):
        counts[f"{name}_with_candidates"] += 1
        shares.append(allocation.fractions)


def _curves(
    table: FloatArray,
) -> tuple[dict[PaidPool, tuple[ValueCurve, ValueCurve]], UniformCurves]:
    """Fit the eight curves of ADR-063 and the four of ADR-061 on the same past tickets."""
    pools, sides, probability, value, payout, returned = table
    probable = probability >= _MINIMUM_PROBABILITY
    sided: dict[PaidPool, tuple[ValueCurve, ValueCurve]] = {}
    uniform: dict[PaidPool, ValueCurve] = {}
    for index, pool in enumerate(PAID_POOLS):
        of_pool = pools == index

        def fitted(rows: BoolArray, name: str = pool) -> ValueCurve:
            try:
                return fit_value_curve(value[rows], payout[rows], returned[rows])
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from exc

        sided[pool] = (
            fitted(of_pool & probable & (sides == MAIN_SIDE)),
            fitted(of_pool & probable & (sides == COVER_SIDE)),
        )
        uniform[pool] = fitted(of_pool)
    return sided, uniform


__all__ = ["RaceResults", "RuleFitSettings", "fit_rule_values"]
