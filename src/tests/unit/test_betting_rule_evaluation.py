"""Tests for the yearly check against a calculation that lists one ticket at a time."""

from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from models.betting.race_rule import RuleValues, decide_race, sided_rule, uniform_rule
from models.dataset.combination_arrays import PAID_POOLS, POOLS, PaidPool, QuinellaQuotes
from models.evaluation.stage_metrics import BootstrapSettings
from models.experiments.betting_rule_evaluation import (
    SIDED,
    UNIFORM,
    CheckResult,
    CheckSettings,
    PurchaseYearResults,
    SeedRun,
    check_purchase_year,
    judge_recoveries,
)
from models.experiments.odds_source import race_tickets
from models.market.payout_ratio import PayoutRatio
from models.probability.trio_market_blend import TrioMarketBlend
from models.serialization.combination_odds_predictions import OddsFold
from tests.combination_fixtures import (
    WORLD_COLUMNS,
    exponents_of,
    outcomes_of,
    predicted_source,
)
from tests.rule_fixtures import curve
from tests.stage_fixtures import StageWorld, stage_world

YEAR = 2019
FOLDS = {
    YEAR: OddsFold(
        exponents_of(YEAR),
        {pool: PayoutRatio((), (1.0,), (9,)) for pool in POOLS},
        TrioMarketBlend(0.9, 0.1),
    )
}


def _world() -> StageWorld:
    """Return one year in which a horse of the first large race does not start."""
    world = stage_world([YEAR], races_per_year=12, sizes=(8, 6, 9), feature_names=WORLD_COLUMNS)
    finish, odds = world.finish.copy(), world.final_odds.copy()
    size = int(world.inputs.sizes[0])
    leaving = int(np.argmax(finish[:size]))
    finish[leaving], odds[leaving] = 0, np.nan
    return replace(world, finish=finish, final_odds=odds)


WORLD = _world()
LARGE = [int(race) for race in np.flatnonzero(WORLD.inputs.sizes >= 8)]
CURVE = curve(np.log(0.95), 1.0)
SIDED_RULE = sided_rule({pool: (CURVE, CURVE) for pool in PAID_POOLS}, 3_000)
UNIFORM_RULE = uniform_rule({pool: CURVE for pool in PAID_POOLS}, 0.05, 60_000)


def _runs(sided: RuleValues = SIDED_RULE, uniform: RuleValues = UNIFORM_RULE) -> list[SeedRun]:
    return [
        SeedRun(seed, predicted_source(WORLD, FOLDS, scale=scale), sided, uniform)
        for seed, scale in ((11, 1.0), (12, 1.15))
    ]


def _results(**changes: Any) -> PurchaseYearResults:
    results = PurchaseYearResults(
        outcomes_of(WORLD), np.isfinite(WORLD.final_odds), held=(), unlisted_payouts=0
    )
    return replace(results, **changes)


def _settings(minimum_passing_seeds: int = 2) -> CheckSettings:
    return CheckSettings(YEAR, 1.0, minimum_passing_seeds, BootstrapSettings(50, 0, 0.9))


def _check(runs: list[SeedRun] | None = None, **changes: Any) -> CheckResult:
    return check_purchase_year(runs or _runs(), _results(**changes), _settings())


def _section(result: CheckResult, name: str) -> Any:
    return result.report[name]


def _tickets(run: SeedRun, races: list[int]) -> list[dict[str, Any]]:
    """List every ticket of some races with its return, straight from the definitions."""
    outcomes = outcomes_of(WORLD)
    rows = []
    for race in races:
        tickets = race_tickets(run.source, race, LARGE.index(race))
        offset = int(WORLD.inputs.offsets[race])
        payouts: list[float] = []
        for pool in PAID_POOLS:
            paid = outcomes.payouts[pool][race]
            assert paid is not None
            payouts.extend(paid.tolist())
        for ticket, payout in enumerate(payouts):
            horses = [int(h) for h in tickets.layout.members[ticket] if h >= 0]
            refunded = any(np.isnan(WORLD.final_odds[offset + horse]) for horse in horses)
            rows.append(
                {
                    "race": race,
                    "ticket": ticket,
                    "pool": PAID_POOLS[int(tickets.layout.pools[ticket])],
                    "value": float(tickets.expected_values[ticket]),
                    "payout": float(tickets.expected_payouts[ticket]),
                    "refunded": refunded,
                    "returned": 1.0 if refunded else payout,
                }
            )
    return rows


def _judged(rows: list[dict[str, Any]], pool: PaidPool | None = None) -> tuple[float, float, int]:
    stake = receipt = 0.0
    count = 0
    for row in rows:
        if row["value"] >= 1.05 and row["payout"] > 1 and pool in (None, row["pool"]):
            size = (row["value"] - 1) / (row["payout"] - 1)
            stake += size
            receipt += size * row["returned"]
            count += 1
    return stake, receipt, count


def test_the_criterion_stakes_every_ticket_in_proportion_to_its_edge() -> None:
    runs = _runs()
    result = _check(runs)
    criterion = _section(result, "criterion")
    recoveries = []
    for run, row in zip(runs, criterion["by_seed"], strict=True):
        rows = _tickets(run, LARGE)
        stake, receipt, count = _judged(rows)
        assert row["seed"] == run.seed
        assert row["recovery_rate"] == pytest.approx(receipt / stake)
        assert row["tickets"] == count
        assert row["interval_lower"] <= row["recovery_rate"] <= row["interval_upper"]
        for pool in PAID_POOLS:
            own_stake, own_receipt, own_count = _judged(rows, pool)
            values = row["pools"][pool]
            assert values["tickets"] == own_count
            assert values["stake_share"] == pytest.approx(own_stake / stake)
            assert values["recovery_rate"] == pytest.approx(own_receipt / own_stake)
        refunded = sum(r["refunded"] and r["value"] >= 1.05 and r["payout"] > 1 for r in rows)
        assert refunded
        assert sum(v["refunded"] for v in row["pools"].values()) == refunded
        recoveries.append(receipt / stake)
    assert criterion["mean_recovery_rate"] == pytest.approx(np.mean(recoveries))
    assert criterion["seeds"] == [11, 12]


@pytest.mark.parametrize(
    ("recoveries", "passing", "passed"),
    [
        ([1.2] * 7 + [0.99] * 3, 7, False),
        ([1.0] * 8 + [0.99, 0.98], 8, False),
        ([1.01] * 8 + [0.99, 0.98], 8, True),
        ([1.0] * 10, 10, True),
        # Rounded to two places the mean would pass.
        ([1.0] * 9 + [0.9999], 9, False),
    ],
)
def test_passing_needs_the_mean_and_eight_seeds(
    recoveries: list[float], passing: int, passed: bool
) -> None:
    settings = CheckSettings(YEAR, 1.0, 8, BootstrapSettings(1, 0, 0.9))
    result = judge_recoveries(range(10), recoveries, settings)
    assert (result["passing_seeds"], result["passed"]) == (passing, passed)


def test_purchases_follow_the_start_times_within_the_yearly_budget() -> None:
    # Two races of one day start in the reverse order of their identifiers.
    run = _runs(sided=replace(SIDED_RULE, scale_yen=3_000_000))[0]
    order = sorted(
        LARGE, key=lambda race: (WORLD.inputs.freeze_at[race], WORLD.inputs.race_ids[race])
    )
    assert order != LARGE
    result = _check([run, _runs()[1]])
    bets: list[Any] = [b for b in result.bets if (b["rule"], b["seed"]) == (SIDED, 11)]
    spent = 0
    expected: list[tuple[str, int]] = []
    receipts = 0
    returned = {(r["race"], r["ticket"]): r["returned"] for r in _tickets(run, LARGE)}
    for race in order:
        tickets = race_tickets(run.source, race, LARGE.index(race))
        decision = decide_race(tickets, run.sided, spent_in_year_yen=spent)
        for ticket, stake in zip(
            decision.tickets.tolist(), decision.stakes_yen.tolist(), strict=True
        ):
            expected.append((WORLD.inputs.race_ids[race], stake))
            receipts += round(stake * returned[race, ticket])
        spent += int(decision.stakes_yen.sum())
    assert [(bet["race_id"], bet["stake_yen"]) for bet in bets] == expected
    row = _section(result, "rules")[SIDED][0]
    assert (row["stake_yen"], row["receipt_yen"]) == (spent, receipts)
    assert sum(bet["receipt_yen"] for bet in bets) == receipts
    assert row["scale_yen"] == 3_000_000
    assert row["skipped_races"]["fewer_than_eight_runners"] == 4


def test_a_full_budget_skips_the_later_races(monkeypatch: pytest.MonkeyPatch) -> None:
    from models.betting import race_rule

    monkeypatch.setattr(race_rule, "YEAR_LIMIT_YEN", 12_000)
    run = _runs(sided=replace(SIDED_RULE, scale_yen=3_000_000))
    row = _section(_check(run), "rules")[SIDED][0]
    assert row["stake_yen"] <= 12_000
    assert row["skipped_races"]["budget_exhausted"] == len(LARGE) - row["purchased_races"]


def test_both_rules_are_reported_for_every_seed() -> None:
    result = _check()
    rules = _section(result, "rules")
    assert [row["seed"] for row in rules[SIDED]] == [11, 12]
    assert [row["seed"] for row in rules[UNIFORM]] == [11, 12]
    assert rules[UNIFORM][0]["strength_floor"] == 0.05
    for name in (SIDED, UNIFORM):
        for row in rules[name]:
            bets: list[Any] = [
                b for b in result.bets if (b["rule"], b["seed"]) == (name, row["seed"])
            ]
            assert sum(bet["stake_yen"] for bet in bets) == row["stake_yen"]
            skipped = sum(row["skipped_races"].values())
            assert row["purchased_races"] + skipped == len(WORLD.inputs.race_ids)


def test_the_seed_spread_lists_the_tickets_that_some_seed_corrects() -> None:
    runs = _runs()
    result = _check(runs)
    expected = set()
    for run in runs:
        for race in LARGE:
            tickets = race_tickets(run.source, race, LARGE.index(race))
            chosen = (
                (tickets.probabilities >= 0.01)
                & (tickets.expected_values >= 1.05)
                & (tickets.expected_payouts > 1)
            )
            for ticket in np.flatnonzero(chosen).tolist():
                pool = PAID_POOLS[int(tickets.layout.pools[ticket])]
                expected.add((WORLD.inputs.race_ids[race], pool, tickets.numbers_of(ticket)))
    spread: list[Any] = list(result.spread)
    rows = {(row["race_id"], row["pool"], tuple(row["horse_numbers"])): row for row in spread}
    assert set(rows) == expected
    summary = _section(result, "seed_spread")
    assert summary["tickets"] == len(expected)
    # The second seed predicts higher payouts, so some tickets are corrected there only.
    one_sided = [row for row in spread if None in row["corrected_values"]]
    assert summary["corrected_by_every_seed"] == len(expected) - len(one_sided) < len(expected)
    row = next(row for row in spread if None not in row["corrected_values"])
    assert row["corrected_values"] == pytest.approx(
        [
            0.95 * chance * payout
            for chance, payout in zip(row["probabilities"], row["expected_payouts"], strict=True)
        ]
    )
    assert set(summary["expected_payout_relative_deviation"]) == {"p10", "p50", "p90"}


def test_races_that_cannot_be_judged_are_left_out_for_every_seed() -> None:
    runs = _runs()
    unpriced, unsettled = LARGE[1], LARGE[2]
    for position, run in enumerate(runs):
        quotes = run.source.inputs.quinella
        odds = list(quotes.odds)
        odds[unpriced] = odds[unpriced].copy()
        odds[unpriced][3] = np.nan
        inputs = replace(run.source.inputs, quinella=QuinellaQuotes(quotes.race_ids, tuple(odds)))
        runs[position] = replace(run, source=replace(run.source, inputs=inputs))
    outcomes = outcomes_of(WORLD)
    status = list(outcomes.payout_status)
    status[unsettled] = "special_payout"
    payouts = {
        pool: tuple(None if r == unsettled else v for r, v in enumerate(outcomes.payouts[pool]))
        for pool in PAID_POOLS
    }
    held = [
        {"race_id": "a", "stage": "freeze", "reason": "conflicting_publications"},
        {"race_id": "b", "stage": "result", "reason": "result_missing"},
    ]
    result = _check(
        runs,
        outcomes=replace(outcomes, payout_status=tuple(status), payouts=payouts),
        held=held,
        unlisted_payouts=2,
    )
    left = [race for race in LARGE if race not in (unpriced, unsettled)]
    assert _section(result, "races") == {
        "predicted": 12,
        "fewer_than_eight_runners": 4,
        "held_without_input": {"conflicting_publications": 1},
        "held_without_result": {"result_not_final": 0, "result_missing": 1},
        "excluded": {"quinella_price_missing": 1, "special_payout": 1},
        "evaluated": len(left),
        "unlisted_payouts": 2,
    }
    stake, receipt, _ = _judged(_tickets(_runs()[0], left))
    first = _section(result, "criterion")["by_seed"][0]
    assert first["recovery_rate"] == pytest.approx(receipt / stake)


def test_a_race_held_for_its_winner_stops_the_check() -> None:
    held = [{"race_id": "a", "stage": "result", "reason": "winner_without_quote"}]
    with pytest.raises(ValueError, match="winner had no price"):
        _check(held=held)


def test_runs_and_results_must_describe_the_same_races() -> None:
    first, second = _runs()
    with pytest.raises(ValueError, match="different seeds"):
        _check([first, replace(second, seed=11)])
    stage = second.source.inputs.stage
    numbers = stage.horse_numbers.copy()
    numbers[7] += 1
    inputs = replace(
        second.source.inputs,
        stage=replace(stage, horse_numbers=numbers),
        predictions=replace(second.source.inputs.predictions, horse_numbers=numbers),
    )
    with pytest.raises(ValueError, match="same races and runners"):
        _check([first, replace(second, source=replace(second.source, inputs=inputs))])
    with pytest.raises(ValueError, match="do not match the predicted races"):
        _check(started=np.ones(3, dtype=np.bool_))
