"""Tests for scoring the combination odds against hand calculations."""

from collections.abc import Mapping
from dataclasses import replace
from itertools import combinations
from typing import Any

import numpy as np
import pytest

from models.dataset.combination_arrays import (
    POOLS,
    CombinationOutcomes,
    Pool,
    combination_count,
)
from models.dataset.stage_arrays import StageLabels
from models.evaluation.stage_metrics import (
    MARGINAL_VALUES,
    BandTotals,
    BootstrapSettings,
    ratio_interval,
    top3_losses,
)
from models.experiments.combination_odds import blended_orders, market_orders, stage_orders
from models.experiments.combination_odds_evaluation import (
    OddsEvaluationSettings,
    OddsSource,
    evaluate_combination_odds,
)
from models.market.payout_ratio import PayoutRatio
from models.probability.trio_market_blend import TrioMarketBlend
from models.serialization.combination_odds_predictions import (
    CombinationOddsPredictions,
    OddsFold,
)
from tests.combination_fixtures import (
    WORLD_COLUMNS,
    combination_inputs,
    exponents_of,
    outcomes_of,
    subset,
    with_older_quotes,
)
from tests.stage_fixtures import StageWorld, stage_world

WORLD = stage_world([2014, 2015], races_per_year=4, sizes=(8, 6, 9), feature_names=WORLD_COLUMNS)
SETTINGS = OddsEvaluationSettings(
    score_years=(2014, 2015),
    bootstrap=BootstrapSettings(50, 0, 0.9),
    odds_bands=(10.0, 50.0),
    win_probability_bands=(0.0, 0.2, 1.0),
    ticket_probability_bands=(0.0, 0.05, 1.0),
)
# The ratio below and above predicted odds of 20: no two pools and no two years share one.
RATIOS: dict[tuple[int, Pool], tuple[float, float]] = {
    (2014, "quinella"): (0.98, 0.95),
    (2014, "wide"): (0.92, 0.85),
    (2014, "trio"): (0.88, 0.75),
    (2015, "quinella"): (1.04, 0.97),
    (2015, "wide"): (0.9, 0.8),
    (2015, "trio"): (0.82, 0.7),
}
BLEND = TrioMarketBlend(0.9, 0.1)
FOLDS = {
    year: OddsFold(
        exponents_of(year),
        {pool: PayoutRatio((np.log(20.0),), RATIOS[year, pool], (3, 3)) for pool in POOLS},
        blend,
    )
    for year, blend in ((2014, None), (2015, BLEND))
}


def _expected(year: int, pool: Pool, raw: Any) -> Any:
    below, above = RATIOS[year, pool]
    return raw * np.where(raw >= 20, above, below)


def _source(world: StageWorld, scale: float = 1.0) -> OddsSource:
    """Predict the true final odds times a factor that differs by combination."""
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
    return OddsSource(combination_inputs(world, 2014), predictions, FOLDS)


def _evaluate(
    world: StageWorld = WORLD,
    outcomes: CombinationOutcomes | None = None,
    delayed: OddsSource | None = None,
    source: OddsSource | None = None,
) -> dict[str, Any]:
    labels: StageLabels = world.labels()
    return evaluate_combination_odds(
        source or _source(world),
        labels,
        world.inputs.horse_ids,
        outcomes or outcomes_of(world),
        SETTINGS,
        delayed=delayed,
    )


def _large(world: StageWorld, year: int | None = None) -> list[int]:
    chosen = world.inputs.sizes >= 8
    if year is not None:
        chosen &= world.inputs.years == year
    return [int(race) for race in np.flatnonzero(chosen)]


def test_errors_weigh_each_combination_by_the_root_of_its_base_price() -> None:
    source, outcomes = _source(WORLD), outcomes_of(WORLD)
    report = _evaluate()
    shares: Mapping[str, list[np.ndarray]] = {"wide": [], "trio": []}
    errors: Mapping[str, list[np.ndarray]] = {"wide": [], "trio": []}
    for race in _large(WORLD, 2015):
        size = int(WORLD.inputs.sizes[race])
        market = market_orders(source.inputs, race)
        index = source.predictions.race_ids.index(WORLD.inputs.race_ids[race])
        low, high = np.triu_indices(size, 1)
        trios = np.array(list(combinations(range(size), 3))).T
        implied = {"wide": market.wide[low, high], "trio": market.trio[tuple(trios)]}
        for pool, probability in implied.items():
            payback = 0.775 if pool == "wide" else 0.75
            raw = source.predictions.odds[pool][index].astype(float)  # type: ignore[index]
            expected = _expected(2015, pool, raw)  # type: ignore[arg-type]
            final = outcomes.final_odds[pool][race]  # type: ignore[index]
            shares[pool].append(np.sqrt(probability / 3 if pool == "wide" else probability))
            errors[pool].append(np.log(np.stack([payback / probability, raw, expected]) / final))
    for pool in ("wide", "trio"):
        weight, error = np.concatenate(shares[pool]), np.concatenate(errors[pool], axis=1)
        actual = report["odds_errors"][pool]["by_year"][1]
        assert (actual["year"], actual["combinations"]) == (2015, len(weight))
        for row, method in enumerate(("baseline", "predicted", "expected")):
            mean = np.average(error[row], weights=weight)
            rmse = np.sqrt(np.average(error[row] ** 2, weights=weight))
            assert actual[method]["mean_error"] == pytest.approx(mean)
            assert actual[method]["rmse"] == pytest.approx(rmse)


def test_win_uses_the_lower_of_the_two_odds_and_quinella_the_freeze_price() -> None:
    source, report = _source(WORLD), _evaluate()
    rows = np.concatenate([np.arange(*WORLD.inputs.offsets[[r, r + 1]]) for r in _large(WORLD)])
    quoted = WORLD.inputs.column("m5_o")[rows]
    final = WORLD.final_odds[rows]
    weight = np.exp(WORLD.inputs.column("m5_lq")[rows] / 2)
    win = report["odds_errors"]["win"]["pooled"]
    assert win["baseline"]["mean_error"] == pytest.approx(
        np.average(np.log(quoted / final), weights=weight)
    )
    # The fixture predicts five percent more than the freeze-time odds, so the quote is lower.
    assert win["expected"] == win["baseline"]
    assert win["predicted"]["mean_error"] == pytest.approx(
        win["baseline"]["mean_error"] + np.log(1.05)
    )

    race = _large(WORLD)[0]
    alone = subset(WORLD, [race])
    year = int(alone.inputs.years[0])
    quinella = evaluate_combination_odds(
        _source(alone),
        alone.labels(),
        alone.inputs.horse_ids,
        outcomes_of(alone),
        replace(SETTINGS, score_years=(year,)),
    )
    odds = source.inputs.quinella.odds[race]
    share = 1 / odds / np.sum(1 / odds)
    error = np.log(odds / outcomes_of(alone).final_odds["quinella"][0])
    summary: Any = quinella["odds_errors"]
    assert summary["quinella"]["pooled"]["baseline"]["mean_error"] == pytest.approx(
        np.average(error, weights=np.sqrt(share))
    )


def test_hits_add_up_every_paid_combination() -> None:
    source, outcomes = _source(WORLD), outcomes_of(WORLD)
    rows = []
    for race in _large(WORLD):
        index = source.predictions.race_ids.index(WORLD.inputs.race_ids[race])
        paid = outcomes.payouts["wide"][race]
        assert paid is not None
        for place in np.flatnonzero(paid):
            raw = float(source.predictions.odds["wide"][index][place])
            year = int(WORLD.inputs.years[race])
            rows.append((race, paid[place], raw, float(_expected(year, "wide", raw)), year))
    table = np.array(rows)
    actual = _evaluate()["hits"]["wide"]

    assert actual["pooled"]["winners"] == len(rows) == 3 * len(_large(WORLD))
    assert actual["pooled"]["paid_over_predicted"] == pytest.approx(
        table[:, 1].sum() / table[:, 2].sum()
    )
    assert actual["pooled"]["paid_over_expected"] == pytest.approx(
        table[:, 1].sum() / table[:, 3].sum()
    )
    paid, predicted, expected = (
        np.array([table[table[:, 0] == race, column].sum() for race in _large(WORLD)])
        for column in (1, 2, 3)
    )
    for name, values in (("predicted", predicted), ("expected", expected)):
        interval = ratio_interval(paid, values, SETTINGS.bootstrap)
        assert interval == pytest.approx(
            tuple(actual["pooled"][f"paid_over_{name}_{side}"] for side in ("lower", "upper"))
        )
        assert interval[0] < actual["pooled"][f"paid_over_{name}"] < interval[1]
    bands = actual["by_expected_payout"]
    assert [(band["lower"], band["upper"]) for band in bands] == [(0, 10), (10, 50), (50, None)]
    counts = np.histogram(table[:, 3], [0, 10, 50, np.inf])[0]
    assert [band["winners"] for band in bands] == counts.tolist()
    assert np.count_nonzero(counts) == 2
    assert [row["year"] for row in actual["by_year"]] == [2014, 2015]
    for row in actual["by_year"]:
        part = table[table[:, 4] == row["year"]]
        assert row["winners"] == len(part)
        assert row["paid_over_predicted"] == pytest.approx(part[:, 1].sum() / part[:, 2].sum())
        assert row["paid_over_expected"] == pytest.approx(part[:, 1].sum() / part[:, 3].sum())
    for band, (low, high) in zip(bands, ((0, 10), (10, 50), (50, np.inf)), strict=True):
        part = table[(table[:, 3] >= low) & (table[:, 3] < high)]
        if not len(part):
            assert (band["paid_over_predicted"], band["paid_over_expected"]) == (None, None)
            continue
        assert band["paid_over_expected"] == pytest.approx(part[:, 1].sum() / part[:, 3].sum())


def test_the_joint_probability_is_scored_with_and_without_the_trio_market() -> None:
    source, labels = _source(WORLD), WORLD.labels()
    names = ("with_trio_market", "stage_models")
    marginals = {
        name: BandTotals(SETTINGS.win_probability_bands, MARGINAL_VALUES) for name in names
    }
    tickets = {
        name: {
            pool: BandTotals(SETTINGS.ticket_probability_bands, ("predicted", "hit"))
            for pool in POOLS
        }
        for name in names
    }
    losses = []
    for race in _large(WORLD, 2015):
        finish = labels.finish_positions[source.inputs.rows(race)]
        placed = tuple(int(np.flatnonzero(finish == place)[0]) for place in (1, 2, 3))
        index = source.predictions.race_ids.index(WORLD.inputs.race_ids[race])
        payouts = _expected(2015, "trio", source.predictions.odds["trio"][index].astype(float))
        both = (
            blended_orders(source.inputs, race, payouts, BLEND),
            stage_orders(source.inputs, race),
        )
        losses.append([top3_losses(orders, placed) for orders in both])  # type: ignore[arg-type]
        for name, orders in zip(names, both, strict=True):
            size = len(finish)
            win = orders.trifecta.sum(axis=(1, 2))
            top2 = win + orders.trifecta.sum(axis=(0, 2))
            top3 = top2 + orders.trifecta.sum(axis=(0, 1))
            actual = [(finish <= last).astype(float) for last in (1, 2, 3)]
            marginals[name].add(win, win, top2, top3, *actual)
            for pool, count in (("quinella", 2), ("wide", 2), ("trio", 3)):
                chosen = np.array(list(combinations(range(size), count))).T
                probability = getattr(orders, pool)[tuple(chosen)]
                first = placed[:2] if pool == "quinella" else placed
                hit = np.all(np.isin(chosen, first), axis=0).astype(float)
                tickets[name][pool].add(probability, probability, hit)  # type: ignore[index]
    expected = np.mean(losses, axis=0)
    report = _evaluate()["joint_probability"]
    # The first year has no blend, so only 2015 is scored.
    assert report["races"] == len(losses)
    assert [row["year"] for row in report["by_year"]] == [2015]
    for row, name in enumerate(("with_trio_market", "stage_models")):
        np.testing.assert_allclose(list(report["pooled"][name].values()), expected[row])
    trio = next(row for row in report["differences"] if row["loss"] == "trio")
    assert trio["mean_difference"] == pytest.approx(expected[0, 4] - expected[1, 4])
    for name in names:
        listed = report["win_probability_bands"][name]
        for band, wanted in zip(listed, marginals[name].report(), strict=True):
            assert band == pytest.approx(wanted)
        for pool in POOLS:
            listed = report["ticket_probability_bands"][name][pool]
            for band, wanted in zip(listed, tickets[name][pool].report(), strict=True):
                assert band == pytest.approx(wanted)
    assert report["win_probability_bands"][names[0]] != report["win_probability_bands"][names[1]]


def test_results_that_cannot_be_used_are_counted_and_left_out() -> None:
    races = _large(WORLD, 2015)
    finish, odds = WORLD.finish.copy(), WORLD.final_odds.copy()
    rows = np.arange(*WORLD.inputs.offsets[[races[0], races[0] + 1]])
    last = rows[np.argmax(finish[rows])]
    finish[last], odds[last] = 0, np.nan  # withdrawn after freeze
    world = replace(WORLD, finish=finish, final_odds=odds)
    outcomes = outcomes_of(world)
    unsettled = {
        pool: tuple(None if race == races[1] else values for race, values in enumerate(lists))
        for pool, lists in outcomes.payouts.items()
    }
    status = tuple(
        "special_payout" if race == races[1] else value
        for race, value in enumerate(outcomes.payout_status)
    )
    outcomes = replace(outcomes, payouts=unsettled, payout_status=status)
    report = _evaluate(world, outcomes, source=_source(world))
    normal = _evaluate()

    counts = report["races"][1]
    assert counts["year"] == 2015
    assert counts["predicted"] == len(races)
    assert counts["payout_status"] == {"final": len(races) - 1, "special_payout": 1}
    assert counts["excluded_from_joint_probability"]["missing_final_odds"] == 1
    assert counts["joint_probability_scored"] == len(races) - 1
    assert report["races"][0]["joint_probability_scored"] is None
    assert report["joint_probability"]["races"] == len(races) - 1
    lost = combination_count("trio", len(rows)) - combination_count("trio", len(rows) - 1)
    difference = (
        normal["odds_errors"]["trio"]["pooled"]["combinations"]
        - report["odds_errors"]["trio"]["pooled"]["combinations"]
    )
    assert difference == lost
    assert (
        report["hits"]["trio"]["pooled"]["winners"]
        == normal["hits"]["trio"]["pooled"]["winners"] - 1
    )


def _without_horse(world: StageWorld, race: int, horse: int) -> StageWorld:
    """Return the world in which one horse of a race was never on sale."""
    inputs = world.inputs
    row = int(inputs.offsets[race]) + horse
    kept = np.delete(np.arange(len(inputs.horse_ids)), row)
    offsets = inputs.offsets.copy()
    offsets[race + 1 :] -= 1
    features = inputs.features[kept].copy()
    rows = slice(int(offsets[race]), int(offsets[race + 1]))
    share = np.exp(features[rows, inputs.feature_names.index("m5_lq")].astype(float))
    features[rows, inputs.feature_names.index("m5_lq")] = np.log(share / share.sum())
    return StageWorld(
        replace(
            inputs,
            offsets=offsets,
            horse_ids=tuple(inputs.horse_ids[index] for index in kept.tolist()),
            horse_numbers=inputs.horse_numbers[kept],
            features=features,
        ),
        world.finish[kept],
        world.final_odds[kept],
    )


def test_the_older_version_is_compared_on_shared_combinations() -> None:
    # A nine-horse race of 2015 runs without one horse in one version or the other.
    race = next(r for r in _large(WORLD, 2015) if WORLD.inputs.sizes[r] == 9)
    rows = slice(int(WORLD.inputs.offsets[race]), int(WORLD.inputs.offsets[race + 1]))
    last = int(np.argmax(WORLD.finish[rows]))
    fewer = _without_horse(WORLD, race, last)

    report = _evaluate(delayed=_source(WORLD))
    same = report["delayed_quotes"]
    assert same["races"] == len(_large(WORLD))
    for pool in ("win", "quinella", "wide", "trio"):
        assert same["normal"]["odds_errors"][pool] == report["odds_errors"][pool]["pooled"]
        assert same["normal"]["hits"][pool] == report["hits"][pool]["pooled"]
    assert same["races_with_other_runners"] == 0
    assert same["normal"] == same["delayed"]
    assert all(row["mean_difference"] == 0 for row in same["joint_probability"]["differences"])

    # The horse left before freeze: the older version still lists it, and it is ignored.
    normal = _evaluate(fewer, delayed=_source(WORLD, 1.1))["delayed_quotes"]
    assert normal["races_with_other_runners"] == 1
    assert set(normal["combinations_left_out"].values()) == {0}
    assert normal["joint_probability"]["races"] == same["joint_probability"]["races"]
    ratio = [normal[side]["hits"]["trio"]["paid_over_predicted"] for side in ("normal", "delayed")]
    assert ratio[1] < ratio[0]

    # The older version misses a horse that ran: its combinations have no older price.
    missing = _evaluate(delayed=_source(fewer))["delayed_quotes"]
    assert missing["combinations_left_out"] == {"win": 1, "quinella": 8, "wide": 8, "trio": 28}
    for pool in ("win", "trio"):
        counts = [
            missing[side]["odds_errors"][pool]["combinations"] for side in ("normal", "delayed")
        ]
        assert counts[0] == counts[1]
    winner = int(np.argmin(WORLD.finish[rows]))
    gone = _evaluate(delayed=_source(_without_horse(WORLD, race, winner)))["delayed_quotes"]
    assert gone["races_with_a_placed_horse_not_on_sale"] == 1
    assert gone["joint_probability"]["races"] == same["joint_probability"]["races"] - 1


def test_the_older_version_is_priced_from_its_own_market() -> None:
    older = with_older_quotes(WORLD)
    report = _evaluate(delayed=_source(older, 1.2))["delayed_quotes"]
    alone = _evaluate(source=_source(older, 1.2))
    assert report["delayed"]["hits"] == {
        pool: hits["pooled"] for pool, hits in alone["hits"].items()
    }
    # Both versions weigh a combination by its freeze-time price, so the errors differ from
    # those of the older version scored alone.
    source, late = _source(WORLD), _source(older, 1.2)
    outcomes = outcomes_of(WORLD)
    weights, errors = [], []
    for race in _large(WORLD):
        size = int(WORLD.inputs.sizes[race])
        low, high = np.triu_indices(size, 1)
        index = source.predictions.race_ids.index(WORLD.inputs.race_ids[race])
        weights.append(np.sqrt(market_orders(source.inputs, race).wide[low, high] / 3))
        raw = late.predictions.odds["wide"][index].astype(float)
        errors.append(np.log(raw / outcomes.final_odds["wide"][race]))
    expected = np.average(np.concatenate(errors), weights=np.concatenate(weights))
    actual = report["delayed"]["odds_errors"]["wide"]["predicted"]["mean_error"]
    assert actual == pytest.approx(expected)
    assert actual != pytest.approx(
        alone["odds_errors"]["wide"]["pooled"]["predicted"]["mean_error"], rel=1e-6
    )
    joint = report["joint_probability"]
    for row in joint["differences"]:
        change = joint["delayed"][row["loss"]] - joint["normal"][row["loss"]]
        assert row["mean_difference"] == pytest.approx(change)
        assert change != 0


@pytest.mark.parametrize("side", ["normal", "delayed"])
def test_a_pair_priced_in_one_version_only_is_left_out_of_both(side: str) -> None:
    race = _large(WORLD)[0]
    source = _source(WORLD)
    odds = [values.copy() for values in source.inputs.quinella.odds]
    odds[race][:5] = np.nan
    quotes = replace(source.inputs.quinella, odds=tuple(odds))
    unpriced = replace(source, inputs=replace(source.inputs, quinella=quotes))
    normal, late = (unpriced, source) if side == "normal" else (source, unpriced)
    report = _evaluate(source=normal, delayed=late)["delayed_quotes"]
    assert report["combinations_left_out"] == {"win": 0, "quinella": 5, "wide": 0, "trio": 0}
    # Everything but the quinella price is the same, so the predictions must score the same.
    errors = [report[name]["odds_errors"]["quinella"] for name in ("normal", "delayed")]
    assert errors[0]["combinations"] == errors[1]["combinations"]
    for method in ("predicted", "expected"):
        assert errors[0][method] == errors[1][method]
    assert report["normal"]["hits"]["quinella"] == report["delayed"]["hits"]["quinella"]


def test_a_race_that_the_older_version_does_not_predict_is_counted() -> None:
    fewer = subset(WORLD, [r for r in range(len(WORLD.inputs.race_ids)) if r != _large(WORLD)[0]])
    report = _evaluate(delayed=_source(fewer))["delayed_quotes"]
    assert report["races_not_predicted"] == 1
    assert report["races"] == len(_large(WORLD)) - 1


def test_a_race_without_final_odds_is_counted_by_pool() -> None:
    outcomes = outcomes_of(WORLD)
    race = _large(WORLD, 2014)[0]
    trio = tuple(
        np.full(len(values), np.nan) if index == race else values
        for index, values in enumerate(outcomes.final_odds["trio"])
    )
    changed = replace(outcomes, final_odds={**outcomes.final_odds, "trio": trio})
    counts = [row["without_final_odds"] for row in _evaluate(outcomes=changed)["races"]]
    assert counts == [
        {"quinella": 0, "wide": 0, "trio": 1},
        {"quinella": 0, "wide": 0, "trio": 0},
    ]


def test_a_dead_heat_is_not_scored_in_either_version() -> None:
    race = _large(WORLD, 2015)[0]
    finish = WORLD.finish.copy()
    rows = np.arange(*WORLD.inputs.offsets[[race, race + 1]])
    finish[rows] = np.where(finish[rows] == 4, 3, finish[rows])
    world = replace(WORLD, finish=finish)
    report = _evaluate(world, source=_source(world), delayed=_source(world))
    scored = len(_large(WORLD, 2015)) - 1
    assert report["joint_probability"]["races"] == scored
    assert report["delayed_quotes"]["joint_probability"]["races"] == scored


def test_a_combination_without_every_price_counts_for_no_method() -> None:
    source = _source(WORLD)
    race = _large(WORLD)[0]
    odds = [values.copy() for values in source.inputs.quinella.odds]
    odds[race][5] = np.nan
    quotes = replace(source.inputs.quinella, odds=tuple(odds))
    unpriced = replace(source, inputs=replace(source.inputs, quinella=quotes))
    normal, actual = (
        _evaluate(source=side)["odds_errors"]["quinella"]["pooled"] for side in (source, unpriced)
    )
    assert actual["combinations"] == normal["combinations"] - 1
    assert np.isfinite(actual["baseline"]["rmse"])


@pytest.mark.parametrize("fewer_side", ["normal", "delayed"])
def test_a_shared_combination_keeps_its_own_price(fewer_side: str) -> None:
    """The two lists differ in order once a horse is missing, so prices must be looked up."""
    race = next(r for r in _large(WORLD, 2015) if WORLD.inputs.sizes[r] == 9)
    rows = slice(int(WORLD.inputs.offsets[race]), int(WORLD.inputs.offsets[race + 1]))
    # Remove the last horse to finish; it must not be the last one listed.
    last = int(np.argsort(WORLD.finish[rows])[-1])
    assert last < 8
    whole = subset(WORLD, [race])
    fewer = subset(_without_horse(WORLD, race, last), [race])
    normal, late = (fewer, whole) if fewer_side == "normal" else (whole, fewer)
    truth = outcomes_of(late).final_odds
    exact = OddsSource(
        combination_inputs(late, 2014),
        CombinationOddsPredictions(
            late.inputs.race_ids,
            np.array([2015]),
            (late.inputs.horse_numbers,),
            {pool: (truth[pool][0].astype(np.float32),) for pool in POOLS},
        ),
        FOLDS,
    )
    report: Any = evaluate_combination_odds(
        _source(normal),
        normal.labels(),
        normal.inputs.horse_ids,
        outcomes_of(normal),
        replace(SETTINGS, score_years=(2015,)),
        delayed=exact,
    )
    for pool in POOLS:
        summary = report["delayed_quotes"]["delayed"]["odds_errors"][pool]["predicted"]
        # The final odds of the fixture are shares of the runners, so one common factor
        # separates the two versions and the spread of the errors vanishes.
        if pool != "wide":
            assert summary["rmse"] == pytest.approx(abs(summary["mean_error"]), rel=1e-5), pool


def test_sides_that_do_not_belong_together_are_rejected() -> None:
    source, outcomes, labels = _source(WORLD), outcomes_of(WORLD), WORLD.labels()
    horses = WORLD.inputs.horse_ids

    def run(**change: Any) -> None:
        values = {"source": source, "labels": labels, "label_horses": horses, **change}
        settings = values.pop("settings", SETTINGS)
        outcome = values.pop("outcomes", outcomes)
        evaluate_combination_odds(
            values["source"], values["labels"], values["label_horses"], outcome, settings
        )

    predictions = source.predictions
    renumbered = replace(
        predictions,
        horse_numbers=(predictions.horse_numbers[0] + 1, *predictions.horse_numbers[1:]),
    )
    fewer = replace(predictions, race_ids=("x", *predictions.race_ids[1:]))
    for change, message in (
        ({"label_horses": ("x", *horses[1:])}, "do not match the predicted runners"),
        ({"outcomes": outcomes_of(WORLD, 3)}, "do not match the predicted runners"),
        ({"settings": replace(SETTINGS, score_years=(2014,))}, "exactly the scored years"),
        ({"source": replace(source, folds={2014: FOLDS[2014]})}, "exactly the scored years"),
        ({"source": replace(source, predictions=renumbered)}, "do not match the runners"),
        ({"source": replace(source, predictions=fewer)}, "do not match the runners"),
    ):
        with pytest.raises(ValueError, match=message):
            run(**change)


def test_a_ratio_interval_resamples_whole_races() -> None:
    settings = BootstrapSettings(200, 1, 0.95)
    assert ratio_interval(np.full(20, 2.0), np.full(20, 4.0), settings) == (0.5, 0.5)
    lower, upper = ratio_interval(np.arange(1.0, 21.0), np.full(20, 10.0), settings)
    assert lower < 1.05 < upper
    # Two races: half of the draws take one of each, whose sums give 10 / 100.
    middle = ratio_interval(
        np.array([1.0, 9.0]), np.array([1.0, 99.0]), replace(settings, confidence=0.2)
    )
    assert middle == (0.1, 0.1)
    with pytest.raises(ValueError, match="one pair of values per race"):
        ratio_interval(np.zeros(0), np.zeros(0), settings)
