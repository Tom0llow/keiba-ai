"""Check one purchase year against the criterion fixed by ADR-061, decision 3 (ADR-068).

The criterion judges every ticket with an uncorrected expected value of 1.05 or more, for
every training seed. The purchases of the two rules are reported beside it and decide
nothing. All seeds see the same races.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

import numpy as np

from models.betting.race_rule import (
    SKIP_REASONS,
    RuleValues,
    corrected_values,
    decide_race,
    valued_tickets,
)
from models.betting.race_tickets import SIDES, RaceTickets
from models.betting.ticket_returns import TicketReturns, settle_race
from models.dataset.combination_arrays import PAID_POOLS, CombinationOutcomes
from models.dataset.stage_arrays import MINIMUM_STAGE_RUNNERS, BoolArray, FloatArray
from models.evaluation.rule_metrics import RacePurchase, purchase_metrics
from models.evaluation.stage_metrics import BootstrapSettings, ratio_interval
from models.experiments.odds_source import (
    OddsSource,
    predicted_places,
    quinella_is_complete,
    race_tickets,
)

SIDED: Final = "adr063"
UNIFORM: Final = "adr061"
PRICE_MISSING: Final = "quinella_price_missing"
# The race day would have predicted such a race and lost every ticket, so leaving it out
# would raise the recovery rate.
_FORBIDDEN_HOLD = "winner_without_quote"
_UNSETTLED_HOLDS = ("result_not_final", "result_missing")
LIMITATIONS: Final = (
    "Passing says that the probabilities and expected payouts hold an edge. It does not prove "
    "that the purchases of a rule return their stakes.",
    "The criterion stakes every ticket with an expected value of 1.05 or more, a very different "
    "mix of pools from the purchases of a rule.",
    "Seeds share the races, so their recovery rates vary far less than another year would. "
    "Intervals resample races and hold the models fixed.",
    "The purchases of one year are few and vary strongly. They do not rank the two rules.",
)


@dataclass(frozen=True)
class CheckSettings:
    """Hold the purchase year, the criterion and the bootstrap of the reported intervals."""

    purchase_year: int
    minimum_recovery: float
    minimum_passing_seeds: int
    bootstrap: BootstrapSettings


@dataclass(frozen=True)
class SeedRun:
    """Hold what one training seed predicts for the purchase year, and its rule values."""

    seed: int
    source: OddsSource
    sided: RuleValues
    uniform: RuleValues


@dataclass(frozen=True)
class PurchaseYearResults:
    """Hold the results of the purchase year in the race order of every run.

    ``held`` lists the races of the year that the datamart left out, and
    ``unlisted_payouts`` counts the paid combinations with a horse that was not on sale.
    """

    outcomes: CombinationOutcomes
    started: BoolArray
    held: Sequence[Mapping[str, str]]
    unlisted_payouts: int


@dataclass(frozen=True)
class CheckResult:
    """Hold the report and the rows behind it."""

    report: dict[str, object]
    bets: list[dict[str, object]]
    spread: list[dict[str, object]]


@dataclass
class _Judged:
    """Sum the criterion's stakes and receipts of one seed, by race and by pool."""

    stakes: list[float] = field(default_factory=list)
    receipts: list[float] = field(default_factory=list)
    pools: FloatArray = field(default_factory=lambda: np.zeros((len(PAID_POOLS), 5)))

    def add(self, tickets: RaceTickets, settlement: TicketReturns) -> None:
        """Stake every valued ticket of one race in proportion to ``(R - 1) / (O - 1)``."""
        chosen = np.flatnonzero(valued_tickets(tickets))
        stakes = (tickets.expected_values[chosen] - 1) / (tickets.expected_payouts[chosen] - 1)
        receipts = stakes * settlement.returns[chosen]
        self.stakes.append(float(stakes.sum()))
        self.receipts.append(float(receipts.sum()))
        values = (
            np.ones(len(chosen)),
            settlement.won[chosen],
            settlement.refunded[chosen],
            stakes,
            receipts,
        )
        pools = tickets.layout.pools[chosen]
        for column, value in enumerate(values):
            weights = np.asarray(value, dtype=np.float64)
            self.pools[:, column] += np.bincount(pools, weights, minlength=len(PAID_POOLS))

    def recovery(self) -> float:
        """Return the receipts over the stakes of all races."""
        total = sum(self.stakes)
        if not total:
            raise ValueError("no ticket reached the expected value of the criterion")
        return sum(self.receipts) / total

    def report(self, bootstrap: BootstrapSettings) -> dict[str, object]:
        """Return the recovery rate, its interval over races and the values of each pool."""
        lower, upper = ratio_interval(np.array(self.receipts), np.array(self.stakes), bootstrap)
        staked = self.pools[:, 3].sum()
        return {
            "recovery_rate": self.recovery(),
            "interval_lower": lower,
            "interval_upper": upper,
            "tickets": int(self.pools[:, 0].sum()),
            "pools": {
                name: {
                    "tickets": int(row[0]),
                    "hits": int(row[1]),
                    "refunded": int(row[2]),
                    "stake_share": float(row[3] / staked),
                    "recovery_rate": float(row[4] / row[3]) if row[3] else None,
                }
                for name, row in zip(PAID_POOLS, self.pools, strict=True)
            },
        }


@dataclass
class _Purchases:
    """Replay one rule of one seed through the year."""

    name: str
    seed: int
    rule: RuleValues
    spent_yen: int = 0
    skipped: Counter[str] = field(default_factory=Counter)
    races: list[RacePurchase] = field(default_factory=list)
    bets: list[dict[str, object]] = field(default_factory=list)

    def add(self, race_id: str, tickets: RaceTickets, settlement: TicketReturns) -> None:
        """Decide one race with what the year has left; receipts never refill the budget."""
        decision = decide_race(tickets, self.rule, spent_in_year_yen=self.spent_yen)
        if decision.skip_reason is not None:
            self.skipped[decision.skip_reason] += 1
            return
        chosen, stakes = decision.tickets, decision.stakes_yen
        receipts = np.rint(stakes * settlement.returns[chosen]).astype(np.int64)
        self.spent_yen += int(stakes.sum())
        pools, sides = tickets.layout.pools[chosen], tickets.sides[chosen]
        self.races.append(RacePurchase(pools, sides, stakes, receipts, settlement.won[chosen]))
        for row, ticket in enumerate(chosen.tolist()):
            self.bets.append(
                {
                    "seed": self.seed,
                    "rule": self.name,
                    "race_id": race_id,
                    "pool": PAID_POOLS[int(pools[row])],
                    "horse_numbers": list(tickets.numbers_of(ticket)),
                    "side": SIDES[int(sides[row])],
                    "probability": float(tickets.probabilities[ticket]),
                    "expected_payout": float(tickets.expected_payouts[ticket]),
                    "expected_value": float(tickets.expected_values[ticket]),
                    "corrected_value": float(decision.corrected_values[row]),
                    "fraction": float(decision.fractions[row]),
                    "stake_yen": int(stakes[row]),
                    "receipt_yen": int(receipts[row]),
                    "refunded": bool(settlement.refunded[ticket]),
                }
            )

    def report(self, small_races: int) -> dict[str, object]:
        """Return the year's metrics with the number of skipped races by reason."""
        counts = {**self.skipped, "fewer_than_eight_runners": small_races}
        return {
            "seed": self.seed,
            "scale_yen": self.rule.scale_yen,
            "strength_floor": self.rule.strength_floor,
            **purchase_metrics(self.races),
            "skipped_races": {reason: counts.get(reason, 0) for reason in SKIP_REASONS},
        }


def check_purchase_year(
    runs: Sequence[SeedRun], results: PurchaseYearResults, settings: CheckSettings
) -> CheckResult:
    """Judge the purchase year and replay both rules for every seed.

    Raises:
        ValueError: If the runs describe other races or runners, the results do not fit, or
            a race was left out because its winner had no price.
    """
    places = _shared_places(runs, settings.purchase_year)
    stage = runs[0].source.inputs.stage
    if (
        results.outcomes.race_ids != stage.race_ids
        or results.started.shape != stage.horse_numbers.shape
    ):
        raise ValueError("the results do not match the predicted races")
    held = Counter(item["reason"] for item in results.held)
    if held[_FORBIDDEN_HOLD]:
        raise ValueError("a race was held because its winner had no price at freeze")
    small = int(np.count_nonzero(stage.sizes < MINIMUM_STAGE_RUNNERS))
    excluded: Counter[str] = Counter()
    evaluated: list[int] = []
    for race in places[0]:
        status = results.outcomes.payout_status[race]
        if not quinella_is_complete(runs[0].source, race):
            excluded[PRICE_MISSING] += 1
        elif status != "final":
            excluded[status] += 1
        else:
            evaluated.append(race)
    if not evaluated:
        raise ValueError("no race of the purchase year can be evaluated")
    # Purchases follow the start times, and the identifier settles equal ones.
    evaluated.sort(key=lambda race: (stage.freeze_at[race], stage.race_ids[race]))
    judged = [_Judged() for _ in runs]
    sided = [_Purchases(SIDED, run.seed, run.sided) for run in runs]
    uniform = [_Purchases(UNIFORM, run.seed, run.uniform) for run in runs]
    spread: list[dict[str, object]] = []
    for race in evaluated:
        payouts = {}
        for pool in PAID_POOLS:
            values = results.outcomes.payouts[pool][race]
            if values is None:
                raise ValueError("a settled race has no payouts")
            payouts[pool] = values
        settlement = settle_race(payouts, results.started[runs[0].source.inputs.rows(race)])
        tickets = [
            race_tickets(run.source, race, place[race])
            for run, place in zip(runs, places, strict=True)
        ]
        for position, seen in enumerate(tickets):
            judged[position].add(seen, settlement)
            for purchases in (sided[position], uniform[position]):
                purchases.add(stage.race_ids[race], seen, settlement)
        spread.extend(_spread_rows(stage.race_ids[race], tickets, [run.sided for run in runs]))
    recoveries = [one.recovery() for one in judged]
    report = {
        "limitations": list(LIMITATIONS),
        "purchase_year": settings.purchase_year,
        "races": {
            "predicted": len(stage.race_ids),
            "fewer_than_eight_runners": small,
            "held_without_input": {
                reason: count
                for reason, count in sorted(held.items())
                if reason not in _UNSETTLED_HOLDS
            },
            "held_without_result": {reason: held[reason] for reason in _UNSETTLED_HOLDS},
            "excluded": dict(sorted(excluded.items())),
            "evaluated": len(evaluated),
            "unlisted_payouts": results.unlisted_payouts,
        },
        "criterion": judge_recoveries([run.seed for run in runs], recoveries, settings)
        | {
            "by_seed": [
                {"seed": run.seed, **one.report(settings.bootstrap)}
                for run, one in zip(runs, judged, strict=True)
            ]
        },
        "rules": {
            SIDED: [purchases.report(small) for purchases in sided],
            UNIFORM: [purchases.report(small) for purchases in uniform],
        },
        "seed_spread": _spread_summary(spread, len(runs)),
    }
    bets = [bet for purchases in (*sided, *uniform) for bet in purchases.bets]
    return CheckResult(report, bets, spread)


def judge_recoveries(
    seeds: Sequence[int], recoveries: Sequence[float], settings: CheckSettings
) -> dict[str, object]:
    """Compare the unrounded recovery rates with the criterion of ADR-061.

    The mean and at least ``minimum_passing_seeds`` single rates must reach the minimum.
    """
    mean = float(np.mean(recoveries))
    passing = sum(value >= settings.minimum_recovery for value in recoveries)
    return {
        "seeds": list(seeds),
        "minimum_recovery": settings.minimum_recovery,
        "minimum_passing_seeds": settings.minimum_passing_seeds,
        "mean_recovery_rate": mean,
        "passing_seeds": passing,
        "passed": bool(
            mean >= settings.minimum_recovery and passing >= settings.minimum_passing_seeds
        ),
    }


def _shared_places(runs: Sequence[SeedRun], year: int) -> list[dict[int, int]]:
    if not runs or len({run.seed for run in runs}) != len(runs):
        raise ValueError("the check needs runs with different seeds")
    first = runs[0].source.inputs
    for run in runs[1:]:
        other = run.source.inputs
        if other.stage.race_ids != first.stage.race_ids or not np.array_equal(
            other.stage.horse_numbers, first.stage.horse_numbers
        ):
            raise ValueError("every seed must predict the same races and runners")
    return [predicted_places(run.source, [year]) for run in runs]


def _spread_rows(
    race_id: str, tickets: Sequence[RaceTickets], rules: Sequence[RuleValues]
) -> list[dict[str, object]]:
    """Return the values of every seed for the tickets that some seed corrects."""
    corrected = np.stack(
        [corrected_values(seen, rule) for seen, rule in zip(tickets, rules, strict=True)]
    )
    rows: list[dict[str, object]] = []
    for ticket in np.flatnonzero(np.isfinite(corrected).any(axis=0)).tolist():
        rows.append(
            {
                "race_id": race_id,
                "pool": PAID_POOLS[int(tickets[0].layout.pools[ticket])],
                "horse_numbers": list(tickets[0].numbers_of(ticket)),
                "probabilities": [float(seen.probabilities[ticket]) for seen in tickets],
                "expected_payouts": [float(seen.expected_payouts[ticket]) for seen in tickets],
                "corrected_values": [
                    value if np.isfinite(value) else None for value in corrected[:, ticket].tolist()
                ],
            }
        )
    return rows


def _spread_summary(rows: Sequence[Mapping[str, object]], seeds: int) -> dict[str, object]:
    """Return how far the seeds differ: quantiles of the relative standard deviation."""
    known = np.array(
        [[np.nan if v is None else v for v in _numbers(row, "corrected_values")] for row in rows]
    ).reshape(-1, seeds)
    result: dict[str, object] = {
        "tickets": len(rows),
        "corrected_by_every_seed": int(np.count_nonzero(np.isfinite(known).all(axis=1))),
    }
    if seeds < 2 or not len(rows):
        return result
    complete = known[np.isfinite(known).all(axis=1)]
    for name, values in (
        ("probability", np.array([_numbers(row, "probabilities") for row in rows])),
        ("expected_payout", np.array([_numbers(row, "expected_payouts") for row in rows])),
        ("corrected_value", complete),
    ):
        if len(values):
            relative = values.std(axis=1, ddof=1) / values.mean(axis=1)
            result[f"{name}_relative_deviation"] = dict(
                zip(
                    ("p10", "p50", "p90"),
                    np.quantile(relative, (0.1, 0.5, 0.9)).tolist(),
                    strict=True,
                )
            )
    return result


def _numbers(row: Mapping[str, object], name: str) -> list[float]:
    values = row[name]
    if not isinstance(values, list):
        raise ValueError(f"{name} must be a list")
    return values


__all__ = [
    "LIMITATIONS",
    "SIDED",
    "UNIFORM",
    "CheckResult",
    "CheckSettings",
    "PurchaseYearResults",
    "SeedRun",
    "check_purchase_year",
    "judge_recoveries",
]
