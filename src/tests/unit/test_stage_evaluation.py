"""Tests for scoring saved stage predictions, against values worked out separately."""

from dataclasses import dataclass, replace
from itertools import combinations, permutations
from typing import cast

import numpy as np
import pytest

from models.dataset.stage_arrays import StageLabels
from models.evaluation.probability_metrics import paired_bootstrap_comparison
from models.evaluation.stage_metrics import LOSS_NAMES, BandTotals, top3_losses
from models.experiments.stage_evaluation import METHODS, EvaluationSettings, evaluate_stages
from models.probability.ordered_top3 import combine_stages
from models.serialization.stage_predictions import StagePredictions
from tests.stage_fixtures import StageWorld, stage_world

SETTINGS = EvaluationSettings(
    score_years=(2014, 2015),
    bootstrap_resamples=20,
    bootstrap_seed=0,
    bootstrap_confidence=0.8,
    win_probability_bands=(0.0, 0.1, 0.25, 1.0),
    ticket_probability_bands=(0.0, 0.01, 0.1, 1.0),
)
# Second, third, market second and market third exponent of each purchase year.
EXPONENTS = {2014: (0.8, 0.7, 0.9, 0.6), 2015: (0.85, 0.65, 0.95, 0.75)}
_NAMES = ("second_exponent", "third_exponent", "market_second_exponent", "market_third_exponent")
FOLDS: list[dict[str, object]] = [
    {"purchase_year": 2013, "stages": None},
    *(
        {"purchase_year": year, "stages": dict(zip(_NAMES, values, strict=True))}
        for year, values in EXPONENTS.items()
    ),
]


def _predictions(world: StageWorld) -> StagePredictions:
    inputs = world.inputs
    rng = np.random.default_rng(5)
    share = inputs.column("m5_lq")
    share = share - np.repeat(
        np.log(np.add.reduceat(np.exp(share), inputs.offsets[:-1])), inputs.sizes
    )

    def normalized(scores: np.ndarray) -> np.ndarray:
        total = np.add.reduceat(np.exp(scores), inputs.offsets[:-1])
        return np.asarray(scores - np.repeat(np.log(total), inputs.sizes))

    placed = np.repeat(inputs.years >= 2014, inputs.sizes)
    log_win = normalized(share + 0.5 * inputs.column("ug"))
    second = []
    for size, year in zip(inputs.sizes.tolist(), inputs.years.tolist(), strict=True):
        matrix = rng.normal(size=(size, size)).astype(np.float32)
        np.fill_diagonal(matrix, np.nan)
        second.append(matrix if year >= 2014 else None)
    return StagePredictions(
        race_ids=inputs.race_ids,
        years=inputs.years,
        offsets=inputs.offsets,
        horse_ids=inputs.horse_ids,
        horse_numbers=inputs.horse_numbers,
        log_market_share=share,
        log_win=log_win,
        final_win_odds=inputs.column("m5_o"),
        win=np.where(placed, np.exp(normalized(1.1 * log_win)), np.nan),
        third_scores=np.where(placed, rng.normal(size=len(share)), np.nan),
        second_scores=tuple(second),
    )


@pytest.fixture
def world() -> StageWorld:
    return stage_world([2013, 2014, 2015], races_per_year=12, sizes=(8, 9, 6))


def _scored(world: StageWorld) -> tuple[StageLabels, tuple[str, ...]]:
    """Return the results of 2014 and 2015 only."""
    everything = world.labels()
    skipped = int(np.count_nonzero(world.inputs.years < 2014))
    first = int(world.inputs.offsets[skipped])
    labels = StageLabels.from_results(
        everything.race_ids[skipped:],
        everything.offsets[skipped:] - first,
        everything.label_usable_after[skipped:],
        everything.finish_positions[first:],
        everything.final_win_odds[first:],
    )
    return labels, world.inputs.horse_ids[first:]


def _by_hand(
    win: np.ndarray, second: np.ndarray, third: np.ndarray, placed: list[int]
) -> list[float]:
    """Calculate the five losses from the definition, horse by horse."""

    def ordered(i: int, j: int, k: int) -> tuple[float, float, float]:
        behind = sum(np.exp(second[i, x]) for x in range(len(win)) if x != i)
        rest = sum(np.exp(third[x]) for x in range(len(win)) if x not in (i, j))
        return win[i], np.exp(second[i, j]) / behind, np.exp(third[k]) / rest

    i, j, k = placed
    first, behind, last = ordered(i, j, k)
    quinella = np.prod(ordered(i, j, k)[:2]) + np.prod(ordered(j, i, k)[:2])
    trio = sum(np.prod(ordered(*order)) for order in permutations(placed))
    return [-np.log(value) for value in (first, behind, last, quinella, trio)]


@dataclass(frozen=True)
class _HandRace:
    """Hold one race scored from the definition; marginals are win, top two and top three."""

    year: int
    size: int
    finish: np.ndarray
    losses: dict[str, list[float]]
    marginals: dict[str, np.ndarray]
    tickets: dict[str, list[tuple[float, bool]]]


def _races_by_hand(world: StageWorld, predictions: StagePredictions) -> list[_HandRace]:
    result = []
    for race in range(12, 36):
        rows = slice(int(world.inputs.offsets[race]), int(world.inputs.offsets[race + 1]))
        size, year = int(world.inputs.sizes[race]), int(world.inputs.years[race])
        finish = world.finish[rows]
        placed = [finish.tolist().index(place) for place in (1, 2, 3)]
        win, log_win = predictions.win[rows], predictions.log_win[rows]
        share = predictions.log_market_share[rows]
        second = cast(np.ndarray, predictions.second_scores[race]).astype(float)

        def same(values: np.ndarray, size: int = size) -> np.ndarray:
            return np.tile(values, (size, 1))

        own_second, own_third, market_second, market_third = EXPONENTS[year]
        methods = {
            "stage_models": (win, second, predictions.third_scores[rows]),
            "one_strength_with_exponents": (win, same(own_second * log_win), own_third * log_win),
            "one_strength": (win, same(np.log(win)), np.log(win)),
            "market": (np.exp(share), same(share), share),
            "market_with_exponents": (
                np.exp(share),
                same(market_second * share),
                market_third * share,
            ),
        }
        tables = {name: combine_stages(*parts).trifecta for name, parts in methods.items()}
        marginals = {
            name: np.cumsum([table.sum((1, 2)), table.sum((0, 2)), table.sum((0, 1))], axis=0)
            for name, table in tables.items()
        }
        table = tables["stage_models"]
        tickets: dict[str, list[tuple[float, bool]]] = {"quinella": [], "wide": [], "trio": []}
        for i, j in combinations(range(size), 2):
            both = sum(table[order] for order in permutations(range(size), 3) if {i, j} <= {*order})
            pair = table[i, j].sum() + table[j, i].sum()
            tickets["quinella"].append((pair, {i, j} == {*placed[:2]}))
            tickets["wide"].append((both, {i, j} <= {*placed}))
        for three in combinations(range(size), 3):
            probability = float(sum(table[order] for order in permutations(three)))
            tickets["trio"].append((probability, {*three} == {*placed}))
        losses = {name: _by_hand(*parts, placed) for name, parts in methods.items()}
        result.append(_HandRace(year, size, finish, losses, marginals, tickets))
    return result


def test_every_method_scores_the_same_races_as_the_definition(world: StageWorld) -> None:
    predictions = _predictions(world)
    labels, horses = _scored(world)
    report = evaluate_stages(predictions, FOLDS, labels, horses, SETTINGS)
    races = _races_by_hand(world, predictions)

    for section, chosen in (
        ("eight_or_more_runners", [race for race in races if race.size >= 8]),
        ("five_to_seven_runners", [race for race in races if race.size < 8]),
    ):
        part = cast(dict[str, object], report[section])
        values = {name: np.array([race.losses[name] for race in chosen]) for name in METHODS}
        years = np.array([race.year for race in chosen])
        assert part["races"] == len(chosen)
        by_year = cast(list[dict[str, object]], part["by_year"])
        assert [(row["year"], row["races"]) for row in by_year] == [
            (year, np.count_nonzero(years == year)) for year in (2014, 2015)
        ]
        for losses, selected in (
            (part["pooled"], years > 0),
            *((row["losses"], years == row["year"]) for row in by_year),
        ):
            for name, table in values.items():
                actual = list(cast(dict[str, dict[str, float]], losses)[name].values())
                np.testing.assert_allclose(actual, table[selected].mean(axis=0), rtol=1e-9)

        differences = cast(list[dict[str, object]], part["differences"])
        assert len(differences) == 20
        for row in differences:
            column = LOSS_NAMES.index(cast(str, row["loss"]))
            direct = paired_bootstrap_comparison(
                values["stage_models"][:, column],
                values[cast(str, row["baseline"])][:, column],
                resamples=20,
                seed=0,
                confidence=0.8,
            )
            assert [
                row[key] for key in ("mean_difference", "interval_lower", "interval_upper")
            ] == pytest.approx(
                [
                    direct.mean_difference,
                    direct.confidence_interval_lower,
                    direct.confidence_interval_upper,
                ]
            )
            assert "conclusion" not in row
    assert any("2026" in text for text in cast(list[str], report["limitations"]))


def test_calibration_tables_equal_sums_over_every_horse_and_ticket(world: StageWorld) -> None:
    predictions = _predictions(world)
    labels, horses = _scored(world)
    report = evaluate_stages(predictions, FOLDS, labels, horses, SETTINGS)
    races = [race for race in _races_by_hand(world, predictions) if race.size >= 8]

    win_bands = cast(dict[str, list[dict[str, float]]], report["win_probability_bands"])
    assert list(win_bands) == ["stage_models", "one_strength_with_exponents", "one_strength"]
    finish = np.concatenate([race.finish for race in races])
    for name, bands in win_bands.items():
        predicted = np.concatenate([race.marginals[name] for race in races], axis=1)
        for band in bands:
            inside = (predicted[0] >= band["lower"]) & (predicted[0] < band["upper"])
            assert band["count"] == np.count_nonzero(inside)
            for last, key in ((1, "win"), (2, "top2"), (3, "top3")):
                assert band[key] == pytest.approx(predicted[last - 1][inside].mean())
                assert band[f"actual_{key}"] == pytest.approx((finish[inside] <= last).mean())

    tickets = cast(dict[str, list[dict[str, float]]], report["ticket_probability_bands"])
    for name, bands in tickets.items():
        by_hand = [item for race in races for item in race.tickets[name]]
        for band in bands:
            chosen = [item for item in by_hand if band["lower"] <= item[0] < band["upper"]]
            assert band["count"] == len(chosen)
            if chosen:
                assert band["predicted"] == pytest.approx(np.mean([item[0] for item in chosen]))
                assert band["hit"] == pytest.approx(np.mean([item[1] for item in chosen]))
        assert sum(item[1] for item in by_hand) == (48 if name == "wide" else 16)


def test_the_winner_section_separates_the_years_without_a_blend(world: StageWorld) -> None:
    predictions = _predictions(world)
    labels = world.labels()
    settings = replace(SETTINGS, score_years=(2013, 2014, 2015))
    report = evaluate_stages(predictions, FOLDS, labels, world.inputs.horse_ids, settings)

    winner = cast(dict[str, dict[str, object]], report["winner"])
    won = world.finish == 1
    assert winner["pooled"]["races"] == 36
    assert winner["pooled"]["win_blend"] is None
    assert winner["pooled"]["winner_model"] == pytest.approx(-predictions.log_win[won].mean())
    late = won & np.isfinite(predictions.win)
    assert winner["pooled_years_with_blend"]["races"] == 24
    assert winner["pooled_years_with_blend"]["win_blend"] == pytest.approx(
        -np.log(predictions.win[late]).mean()
    )
    final = 1 / world.final_odds
    share = final / np.repeat(np.add.reduceat(final, world.inputs.offsets[:-1]), world.inputs.sizes)
    assert winner["pooled"]["final_market"] == pytest.approx(-np.log(share[won]).mean())
    differences = cast(list[dict[str, object]], report["winner"]["differences"])  # type: ignore[index]
    model, blend = -predictions.log_win[late].mean(), -np.log(predictions.win[late]).mean()
    everywhere = -predictions.log_win[won].mean() + predictions.log_market_share[won].mean()
    assert [
        (row["method"], row["baseline"], row["races"], row["mean_difference"])
        for row in differences
    ] == [
        ("winner_model", "market", 36, pytest.approx(everywhere)),
        (
            "win_blend",
            "market",
            24,
            pytest.approx(blend + predictions.log_market_share[late].mean()),
        ),
        ("win_blend", "winner_model", 24, pytest.approx(blend - model)),
    ]
    by_year = cast(list[dict[str, object]], report["winner"]["by_year"])  # type: ignore[index]
    assert [row["win_blend"] is None for row in by_year] == [True, False, False]
    row_years = np.repeat(world.inputs.years, world.inputs.sizes)
    for row in by_year:
        here = won & (row_years == row["year"])
        assert row["races"] == 12
        assert row["winner_model"] == pytest.approx(-predictions.log_win[here].mean())
        assert row["market"] == pytest.approx(-predictions.log_market_share[here].mean())
        assert row["final_market"] == pytest.approx(-np.log(share[here]).mean())
        if row["win_blend"] is not None:
            assert row["win_blend"] == pytest.approx(-np.log(predictions.win[here]).mean())
    # A year without place models has winner scores only.
    large = cast(dict[str, list[dict[str, int]]], report["eight_or_more_runners"])
    assert [row["year"] for row in large["by_year"]] == [2014, 2015]
    counts = cast(list[dict[str, object]], report["races"])
    names = ("winner_scored", "eight_or_more_runners", "five_to_seven_runners")
    assert [[row[name] for name in names] for row in counts] == [
        [12, None, None],
        [12, 8, 4],
        [12, 8, 4],
    ]


def test_a_winner_without_a_blended_probability_is_an_error(world: StageWorld) -> None:
    predictions = _predictions(world)
    labels, horses = _scored(world)
    predictions.win[int(np.flatnonzero(world.finish == 1)[-1])] = 0.0
    with pytest.raises(ValueError, match="no probability"):
        evaluate_stages(predictions, FOLDS, labels, horses, SETTINGS)


def test_excluded_races_are_counted_by_reason_and_not_scored(world: StageWorld) -> None:
    predictions = _predictions(world)
    offsets = world.inputs.offsets
    world.final_odds[int(offsets[12])] = np.nan
    second = int(offsets[13]) + world.finish[offsets[13] : offsets[14]].tolist().index(2)
    world.finish[second] = 0
    labels, horses = _scored(world)
    report = evaluate_stages(predictions, FOLDS, labels, horses, SETTINGS)

    (first_year, second_year) = cast(list[dict[str, object]], report["races"])
    assert first_year["excluded"] == {
        "tied_first": 0,
        "missing_final_odds": 1,
        "tied_second_or_third": 0,
        "missing_second_or_third": 1,
    }
    assert (first_year["predicted"], first_year["winner_scored"]) == (12, 11)
    assert (first_year["eight_or_more_runners"], first_year["five_to_seven_runners"]) == (6, 4)
    assert second_year["winner_scored"] == 12
    assert cast(dict[str, object], report["eight_or_more_runners"])["races"] == 14


def test_delayed_quotes_keep_a_horse_that_was_withdrawn_later(world: StageWorld) -> None:
    predictions = _predictions(world)
    labels, horses = _scored(world)
    # Race 12 has one more runner ten minutes before the start, listed before the others.
    # Race 13 is missing, and the winner of race 15 was not on sale.
    offsets = world.inputs.offsets
    size = int(world.inputs.sizes[12])
    first = int(offsets[12])
    winner = int(offsets[15]) + world.finish[offsets[15] : offsets[16]].tolist().index(1)
    kept = [row for row in range(int(offsets[-1])) if not offsets[13] <= row < offsets[14]]
    order = [*kept[:first], -1, *kept[first:]]

    def column(values: np.ndarray, extra: float) -> np.ndarray:
        return np.array([extra if row < 0 else values[row] for row in order])

    sizes = [int(n) for race, n in enumerate(world.inputs.sizes) if race != 13]
    sizes[12] += 1
    second = [matrix for race, matrix in enumerate(predictions.second_scores) if race != 13]
    wider = np.zeros((size + 1, size + 1), dtype=np.float32)
    wider[1:, 1:] = cast(np.ndarray, predictions.second_scores[12])
    np.fill_diagonal(wider, np.nan)
    second[12] = wider
    win = column(predictions.win, 0.2)
    win[first + 1 : first + 1 + size] *= 0.8
    names = [
        f"other{row}" if row == winner else world.inputs.horse_ids[row]
        for row in range(int(offsets[-1]))
    ]
    delayed = replace(
        predictions,
        race_ids=tuple(name for race, name in enumerate(world.inputs.race_ids) if race != 13),
        years=np.delete(world.inputs.years, 13),
        offsets=np.concatenate(([0], np.cumsum(sizes))),
        horse_ids=tuple("withdrawn" if row < 0 else names[row] for row in order),
        horse_numbers=column(world.inputs.horse_numbers, 0),
        log_market_share=column(predictions.log_market_share, -2.0),
        log_win=column(predictions.log_win, -2.0),
        final_win_odds=column(predictions.final_win_odds, 9.0),
        win=win,
        third_scores=column(predictions.third_scores, 0.0),
        second_scores=tuple(second),
    )
    report = evaluate_stages(predictions, FOLDS, labels, horses, SETTINGS, delayed=delayed)
    late = cast(dict[str, object], report["delayed_quotes"])

    assert late["races_with_other_runners"] == 1
    assert late["races_not_predicted"] == 1
    assert late["races_with_a_placed_horse_not_on_sale"] == 1
    assert late["races"] == 14
    normal, older = (cast(dict[str, dict[str, float]], late[key]) for key in ("normal", "delayed"))
    # Only race 12 differs; its winner loses the 20% given to the withdrawn horse.
    assert older["stage_models"]["first"] - normal["stage_models"]["first"] == pytest.approx(
        -np.log(0.8) / 14
    )
    placed = [world.finish[first : first + size].tolist().index(place) for place in (1, 2, 3)]
    expected = _by_hand(
        win[first : first + size + 1],
        wider.astype(float),
        np.append(0.0, predictions.third_scores[first : first + size]),
        [position + 1 for position in placed],
    )
    before = top3_losses(
        combine_stages(
            predictions.win[first : first + size],
            cast(np.ndarray, predictions.second_scores[12]).astype(float),
            predictions.third_scores[first : first + size],
        ),
        (placed[0], placed[1], placed[2]),
    )
    gap = [older["stage_models"][name] - normal["stage_models"][name] for name in older["market"]]
    np.testing.assert_allclose(gap, (np.array(expected) - before) / 14, atol=1e-12)
    differences = cast(list[dict[str, object]], late["differences"])
    assert [row["mean_difference"] for row in differences] == pytest.approx(
        [older[name][loss] - normal[name][loss] for name in older for loss in older[name]]
    )


def test_labels_must_belong_to_the_predicted_rows(world: StageWorld) -> None:
    predictions = _predictions(world)
    labels, horses = _scored(world)
    with pytest.raises(ValueError, match="do not match the predicted rows"):
        evaluate_stages(predictions, FOLDS, labels, (*horses[1:], horses[0]), SETTINGS)
    with pytest.raises(ValueError, match="do not match the predicted rows"):
        evaluate_stages(predictions, FOLDS, world.labels(), world.inputs.horse_ids, SETTINGS)
    with pytest.raises(ValueError, match="do not cover every scored year"):
        evaluate_stages(
            predictions, FOLDS, labels, horses, replace(SETTINGS, score_years=(2015, 2016))
        )


def test_bands_hold_their_lower_edge_and_the_last_one_both() -> None:
    bands = BandTotals((0.0, 0.1, 0.5, 1.0), ("hit",))
    bands.add(np.array([0.0, 0.1, 0.4999, 1.0]), np.array([1.0, 0.0, 1.0, 1.0]))
    bands.add(np.array([1.0 + 1e-12]), np.array([0.0]))
    assert [(row["count"], row["hit"]) for row in bands.report()] == [(1, 1.0), (2, 0.5), (2, 0.5)]
    with pytest.raises(ValueError, match="rise from zero to one"):
        BandTotals((0.1, 1.0), ("hit",))


def test_an_impossible_result_is_an_error() -> None:
    orders = combine_stages(np.array([1.0, 0.0, 0.0]), np.zeros((3, 3)), np.zeros(3))
    with pytest.raises(ValueError, match="no probability"):
        top3_losses(orders, (1, 0, 2))
