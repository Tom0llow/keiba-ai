"""Tests for the yearly values of both rules: which tickets, which results, which years."""

from dataclasses import replace
from datetime import UTC, datetime

import numpy as np
import pytest

from models.betting.fitted_rules import FittedRules
from models.betting.race_rule import allocate_race, sided_rule, uniform_rule
from models.betting.rule_scale import sided_scale, uniform_scale
from models.betting.value_correction import ValueCurve, fit_value_curve
from models.dataset.combination_arrays import PAID_POOLS, POOLS, PaidPool, QuinellaQuotes
from models.experiments.betting_rule_fit import RaceResults, RuleFitSettings, fit_rule_values
from models.experiments.odds_source import OddsSource, predicted_places, race_tickets
from models.market.payout_ratio import PayoutRatio
from models.probability.trio_market_blend import TrioMarketBlend
from models.serialization.combination_odds_predictions import OddsFold
from tests.combination_fixtures import (
    WORLD_COLUMNS,
    exponents_of,
    outcomes_of,
    predicted_source,
    usable_times,
)
from tests.stage_fixtures import StageWorld, stage_world

YEARS = range(2015, 2019)
SETTINGS = RuleFitSettings(purchase_year=2019, first_fit_year=2015, scale_years=2)
# As in every year of the world, the first race freezes at six o'clock (UTC) on 4 January.
FIRST_FREEZE = datetime(2019, 1, 4, 6, 0, tzinfo=UTC)
FOLDS = {
    year: OddsFold(
        exponents_of(year),
        {pool: PayoutRatio((), (1.0 + index / 50,), (9,)) for index, pool in enumerate(POOLS)},
        TrioMarketBlend(0.9, 0.1),
    )
    for year in YEARS
}
WORLD = stage_world(YEARS, races_per_year=60, sizes=(8, 9, 6), feature_names=WORLD_COLUMNS)


def _results(world: StageWorld) -> RaceResults:
    return RaceResults(
        outcomes_of(world),
        np.isfinite(world.final_odds),
        usable_times(world, len(world.inputs.race_ids)),
    )


def _source(world: StageWorld) -> OddsSource:
    return predicted_source(world, FOLDS, scale=0.85)


def _fit(world: StageWorld, results: RaceResults | None = None) -> FittedRules:
    return fit_rule_values(_source(world), results or _results(world), FIRST_FREEZE, SETTINGS)


@pytest.fixture(scope="module")
def fitted() -> FittedRules:
    return _fit(WORLD)


def _past(world: StageWorld, year: int) -> list[tuple[int, int, float, float, float, float]]:
    """List pool, side, P, R, payout and return of every past ticket, one ticket at a time."""
    source, outcomes = _source(world), outcomes_of(world)
    opening = datetime(year, 1, 4, 6, 0, tzinfo=UTC)
    usable = usable_times(world, len(world.inputs.race_ids))
    rows = []
    for race, index in predicted_places(source, YEARS).items():
        if world.inputs.years[race] >= year or usable[race] >= opening:
            continue
        tickets = race_tickets(source, race, index)
        offset = int(world.inputs.offsets[race])
        started = np.isfinite(world.final_odds[offset:])
        values: list[float] = []
        for pool in PAID_POOLS:
            paid = outcomes.payouts[pool][race]
            assert paid is not None
            values.extend(paid.tolist())
        for ticket, returned in enumerate(values):
            horses = tickets.layout.members[ticket]
            if not all(started[horse] for horse in horses if horse >= 0):
                continue
            probability = float(tickets.probabilities[ticket])
            payout = float(tickets.expected_payouts[ticket])
            if probability * payout >= 1.05 and payout > 1:
                rows.append(
                    (
                        int(tickets.layout.pools[ticket]),
                        int(tickets.sides[ticket]),
                        probability,
                        probability * payout,
                        payout,
                        returned,
                    )
                )
    return rows


def _curves(
    world: StageWorld, year: int
) -> tuple[dict[PaidPool, tuple[ValueCurve, ValueCurve]], dict[PaidPool, ValueCurve]]:
    rows = np.array(_past(world, year))

    def curve(chosen: np.ndarray) -> ValueCurve:
        return fit_value_curve(rows[chosen, 3], rows[chosen, 4], rows[chosen, 5])

    sided: dict[PaidPool, tuple[ValueCurve, ValueCurve]] = {}
    uniform: dict[PaidPool, ValueCurve] = {}
    for index, pool in enumerate(PAID_POOLS):
        own = rows[:, 0] == index
        likely = own & (rows[:, 2] >= 0.01)
        sided[pool] = (curve(likely & (rows[:, 1] == 0)), curve(likely & (rows[:, 1] == 1)))
        uniform[pool] = curve(own)
    return sided, uniform


def test_curves_rest_on_the_past_tickets_of_their_pool_and_side(fitted: FittedRules) -> None:
    sided, uniform = _curves(WORLD, 2019)
    for pool in PAID_POOLS:
        for mine, expected in zip(fitted.sided.curves[pool], sided[pool], strict=True):
            assert mine.tickets == expected.tickets
            assert (mine.intercept, mine.slope) == pytest.approx(
                (expected.intercept, expected.slope), rel=1e-9
            )
        assert fitted.uniform.curves[pool][0] == fitted.uniform.curves[pool][1]
        assert fitted.uniform.curves[pool][0].tickets == uniform[pool].tickets
        # A ticket below one percent enters only the curves of ADR-061.
    assert sum(c.tickets for pair in fitted.sided.curves.values() for c in pair) < sum(
        pair[0].tickets for pair in fitted.uniform.curves.values()
    )


def test_scale_and_floor_come_from_shares_with_the_curves_of_their_own_past(
    fitted: FittedRules,
) -> None:
    source = _source(WORLD)
    sided_shares: dict[int, list[np.ndarray]] = {2017: [], 2018: []}
    uniform_shares: dict[int, list[np.ndarray]] = {2017: [], 2018: []}
    for year in (2017, 2018):
        sided, uniform = _curves(WORLD, year)
        for race, index in predicted_places(source, YEARS).items():
            if WORLD.inputs.years[race] != year:
                continue
            tickets = race_tickets(source, race, index)
            for rule, shares in (
                (sided_rule(sided, 1), sided_shares),
                (uniform_rule(uniform, 0.0, 1), uniform_shares),
            ):
                allocation = allocate_race(tickets, rule)
                if len(allocation.tickets):
                    shares[year].append(allocation.fractions)
    assert fitted.sided.scale_yen == sided_scale(sided_shares)
    # Far fewer than 300 races a year have a candidate here.
    assert fitted.uniform.strength_floor == 0
    assert fitted.uniform.scale_yen == uniform_scale(uniform_shares)
    assert [year.year for year in fitted.years] == [2017, 2018]
    assert max(fitted.sided_spending.values()) <= 100_000
    assert sum(fitted.uniform_spending.values()) <= 180_000
    counts = fitted.years[1].counts
    assert counts["sided_with_candidates"] == len(sided_shares[2018])
    assert counts["races"] == int(
        np.count_nonzero((WORLD.inputs.years == 2018) & (WORLD.inputs.sizes >= 8))
    )


def _same(left: FittedRules, right: FittedRules) -> bool:
    return (left.sided, left.uniform) == (right.sided, right.uniform)


def _changed_finish(races: list[int]) -> StageWorld:
    """Reverse the finish of some races, which changes what every ticket returned."""
    finish = WORLD.finish.copy()
    for race in races:
        rows = slice(int(WORLD.inputs.offsets[race]), int(WORLD.inputs.offsets[race + 1]))
        finish[rows] = finish[rows].max() + 1 - finish[rows]
    return replace(WORLD, finish=finish)


def test_results_that_are_not_usable_at_the_first_freeze_change_nothing(
    fitted: FittedRules,
) -> None:
    usable = usable_times(WORLD, len(WORLD.inputs.race_ids))
    late = [race for race, time in enumerate(usable) if time >= FIRST_FREEZE]
    assert late
    source = _source(WORLD)
    changed = fit_rule_values(source, _results(_changed_finish(late)), FIRST_FREEZE, SETTINGS)
    assert _same(changed, fitted)
    assert changed.last_label_usable_after < FIRST_FREEZE
    # The last usable race with eight runners counts.
    large = np.flatnonzero(WORLD.inputs.sizes[: min(late)] >= 8)
    known = _changed_finish([int(large[-1])])
    assert not _same(fit_rule_values(source, _results(known), FIRST_FREEZE, SETTINGS), fitted)


def test_a_year_is_allocated_with_the_results_before_it(fitted: FittedRules) -> None:
    source = _source(WORLD)
    of_2018 = np.flatnonzero(WORLD.inputs.years == 2018).tolist()
    changed = fit_rule_values(source, _results(_changed_finish(of_2018)), FIRST_FREEZE, SETTINGS)
    assert changed.years == fitted.years
    assert changed.sided.scale_yen == fitted.sided.scale_yen
    assert changed.sided.curves != fitted.sided.curves
    # The last day of 2017 is not usable when 2018 opens, but it is when 2019 does.
    usable = usable_times(WORLD, len(WORLD.inputs.race_ids))
    opening = datetime(2018, 1, 4, 6, 0, tzinfo=UTC)
    late = [
        race
        for race, time in enumerate(usable)
        if WORLD.inputs.years[race] == 2017 and time >= opening
    ]
    changed = fit_rule_values(source, _results(_changed_finish(late)), FIRST_FREEZE, SETTINGS)
    assert changed.years == fitted.years
    assert changed.sided.curves != fitted.sided.curves


def test_refunded_tickets_fit_no_curve(fitted: FittedRules) -> None:
    race = int(np.flatnonzero((WORLD.inputs.years == 2016) & (WORLD.inputs.sizes >= 8))[0])
    offset = int(WORLD.inputs.offsets[race])
    finish, odds = WORLD.finish.copy(), WORLD.final_odds.copy()
    # The last horse leaves the race; the places of the others close up.
    size = int(WORLD.inputs.sizes[race])
    leaving = offset + int(np.argmax(finish[offset : offset + size]))
    finish[leaving], odds[leaving] = 0, np.nan
    changed = replace(WORLD, finish=finish, final_odds=odds)
    result = fit_rule_values(_source(WORLD), _results(changed), FIRST_FREEZE, SETTINGS)
    count = sum(pair[0].tickets for pair in result.uniform.curves.values())
    tickets = race_tickets(_source(WORLD), race, predicted_places(_source(WORLD), YEARS)[race])
    with_horse = (tickets.layout.members == leaving - offset).any(axis=1)
    valued = (tickets.expected_values >= 1.05) & (tickets.expected_payouts > 1)
    assert np.count_nonzero(with_horse & valued)
    assert count == sum(
        pair[0].tickets for pair in fitted.uniform.curves.values()
    ) - np.count_nonzero(with_horse & valued)


def test_races_without_a_price_or_a_settlement_are_counted_and_left_out() -> None:
    source, results = _source(WORLD), _results(WORLD)
    chosen = np.flatnonzero((WORLD.inputs.years == 2018) & (WORLD.inputs.sizes >= 8)).tolist()
    unpriced, unsettled = chosen[:2], chosen[2:5]
    odds = list(source.inputs.quinella.odds)
    for race in unpriced:
        odds[race] = odds[race].copy()
        odds[race][-1] = np.nan
    quotes = QuinellaQuotes(source.inputs.quinella.race_ids, tuple(odds))
    source = replace(source, inputs=replace(source.inputs, quinella=quotes))
    payouts = {
        pool: tuple(
            None if race in unsettled else values
            for race, values in enumerate(results.outcomes.payouts[pool])
        )
        for pool in PAID_POOLS
    }
    results = replace(results, outcomes=replace(results.outcomes, payouts=payouts))
    fitted = fit_rule_values(source, results, FIRST_FREEZE, SETTINGS)
    counts = fitted.years[1].counts
    assert (counts["quinella_price_missing"], counts["not_settled"]) == (2, 3)
    # An unsettled race still shows what the rule would have staked.
    assert counts["races"] == len(chosen) - 2
    assert fitted.fitted_races == _fit(WORLD).fitted_races - 5


def test_a_race_without_a_solution_buys_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from models.experiments import betting_rule_fit

    calls = 0

    def sometimes(*arguments: object) -> object:
        nonlocal calls
        calls += 1
        if calls <= 4:
            raise RuntimeError("no convergence")
        return allocate_race(*arguments)  # type: ignore[arg-type]

    monkeypatch.setattr(betting_rule_fit, "allocate_race", sometimes)
    counts = _fit(WORLD).years[0].counts
    assert (counts["sided_not_solved"], counts["uniform_not_solved"]) == (2, 2)


def test_mismatched_inputs_are_rejected() -> None:
    source, results = _source(WORLD), _results(WORLD)
    with pytest.raises(ValueError, match="do not cover exactly"):
        fit_rule_values(
            source,
            results,
            FIRST_FREEZE.replace(year=2020),
            replace(SETTINGS, purchase_year=2020),
        )
    with pytest.raises(ValueError, match="do not match the predicted races"):
        fit_rule_values(
            source, replace(results, started=results.started[1:]), FIRST_FREEZE, SETTINGS
        )
    with pytest.raises(ValueError, match="time zone"):
        fit_rule_values(source, results, FIRST_FREEZE.replace(tzinfo=None), SETTINGS)
    for year in (2018, 2020):
        with pytest.raises(ValueError, match="lie in the purchase year"):
            fit_rule_values(source, results, FIRST_FREEZE.replace(year=year), SETTINGS)
    with pytest.raises(ValueError, match="must precede"):
        RuleFitSettings(purchase_year=2019, first_fit_year=2017, scale_years=2)
    with pytest.raises(ValueError, match="positive"):
        RuleFitSettings(purchase_year=2019, first_fit_year=2015, scale_years=0)
