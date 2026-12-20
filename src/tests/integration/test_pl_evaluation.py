"""Evaluate yearly-fold PL variants against the market with the real LightGBM backend."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Literal, cast

import numpy as np
import pyarrow as pa
import pytest

from models.dataset.race_arrays import RaceArrays
from models.evaluation.probability_metrics import race_probability_metrics
from models.experiments.pl_evaluation import (
    COMPARED_METRICS,
    PREDICTION_SCHEMA,
    PLEvaluationSettings,
    PLVariant,
    evaluate_pl,
)
from models.probability.plackett_luce import (
    RaceLayout,
    StageScores,
    StageTemperatures,
    top3_marginal_probabilities,
)
from models.serialization.race_subsets import JRA_FLAT_GRADED_STAKES_V1
from tests.pl_fixtures import pl_parameters, synthetic_race_arrays

YEARS = (2020, 2021, 2022, 2023)
_INCOMPLETE_SUBSET = "incomplete_market_subset"
_NO_GRADED_RACES = {JRA_FLAT_GRADED_STAKES_V1: frozenset[str]()}


def _settings(**changes: object) -> PLEvaluationSettings:
    settings = PLEvaluationSettings(
        train_start_year=2020,
        test_years=(2022, 2023),
        variants=(
            PLVariant("all_columns"),
            PLVariant("without_market", ("market_feature",)),
        ),
        lightgbm=pl_parameters(),
        num_boost_round=60,
        early_stopping_rounds=10,
        temperature_bounds=(0.05, 20.0),
        probability_chunk_races=16,
        bootstrap_resamples=200,
        bootstrap_seed=0,
        bootstrap_confidence=0.95,
        probability_bands=(0.0, 0.1, 0.3, 1.0),
        odds_bands=(1.0, 5.0, 20.0),
    )
    return replace(settings, **changes)  # type: ignore[arg-type]


def _arrays() -> RaceArrays:
    return synthetic_race_arrays(YEARS, races_per_year=60, seed=11)


def test_evaluation_reports_every_variant_fold_and_the_market_complete_comparison() -> None:
    arrays = _arrays()

    result = evaluate_pl(arrays, _settings(), race_subsets=_NO_GRADED_RACES)

    report = result.report
    variants = cast(list[dict[str, object]], report["variants"])
    assert [variant["name"] for variant in variants] == ["all_columns", "without_market"]
    assert [variant["temperature_mode"] for variant in variants] == ["single", "single"]
    assert variants[1]["feature_names"] == ["signal", "noise"]
    folds = cast(list[dict[str, object]], report["folds"])
    assert [fold["test_year"] for fold in folds] == [2022, 2023]
    first = folds[0]
    counts = cast(dict[str, int], first["counts"])
    assert counts["test_races"] == 60
    assert counts["test_market_incomplete_races"] == 1
    assert counts["test_market_complete_races"] == 59
    assert first["train_years"] == [2020, 2020]
    fold_variants = cast(dict[str, dict[str, object]], first["variants"])
    assert fold_variants["without_market"]["feature_names"] == ["signal", "noise"]
    assert fold_variants["all_columns"]["feature_names"] == ["signal", "noise", "market_feature"]
    comparison = cast(dict[str, object], fold_variants["all_columns"]["market_complete_races"])
    assert comparison["race_count"] == 59
    calibrated = cast(dict[str, dict[str, object]], comparison["comparison"])["calibrated"]
    assert set(calibrated) == set(COMPARED_METRICS)
    complete_calibration = cast(dict[str, list[dict[str, object]]], comparison["calibration"])
    assert set(complete_calibration) == {"win", "top2", "top3"}
    first_test_race = next(index for index, year in enumerate(arrays.years) if year == 2022)
    complete_rows = counts["test_rows"] - int(arrays.group_sizes[first_test_race])
    assert sum(cast(int, item["count"]) for item in complete_calibration["win"]) == complete_rows
    assert sum(cast(int, item["count"]) for item in complete_calibration["top2"]) == complete_rows
    assert sum(cast(int, item["count"]) for item in complete_calibration["top3"]) == complete_rows
    pooled = cast(dict[str, dict[str, object]], report["pooled"])
    pooled_market = cast(dict[str, object], pooled["all_columns"]["market_complete_races"])
    assert pooled_market["race_count"] == 118
    pooled_all = cast(dict[str, dict[str, object]], pooled["all_columns"]["all_test_races"])
    assert pooled_all["calibrated"]["race_count"] == 120


def test_predictions_follow_the_schema_and_leave_incomplete_market_q_null() -> None:
    arrays = _arrays()

    predictions = evaluate_pl(arrays, _settings(), race_subsets=_NO_GRADED_RACES).predictions

    assert predictions.schema.equals(PREDICTION_SCHEMA)
    # The persisted column order is part of the predictions contract (ADR-035, ADR-055, ADR-056).
    assert predictions.column_names == [
        "variant",
        "test_year",
        "race_id",
        "horse_id",
        "finish_position",
        "score",
        "first_stage_offset",
        "third_stage_offset",
        "temperature",
        "stage1_temperature",
        "stage2_temperature",
        "stage3_temperature",
        "p_win",
        "p_top2",
        "p_top3",
        "market_win_odds",
        "market_q",
        "in_jra_flat_graded_stakes",
    ]
    assert predictions.num_rows == 2 * sum(
        int(size)
        for size, year in zip(arrays.group_sizes, arrays.years, strict=True)
        if year >= 2022
    )
    rows = predictions.filter(
        pa.compute.equal(predictions.column("variant"), "all_columns")
    ).to_pylist()
    incomplete = {row["race_id"] for row in rows if row["market_win_odds"] is None}
    assert len(incomplete) == 2
    assert all(row["market_q"] is None for row in rows if row["race_id"] in incomplete)
    assert all(row["market_q"] is not None for row in rows if row["race_id"] not in incomplete)
    assert all(
        row["stage1_temperature"] == row["temperature"]
        and row["stage2_temperature"] == row["temperature"]
        and row["stage3_temperature"] == row["temperature"]
        for row in rows
    )
    for race_id in {row["race_id"] for row in rows}:
        race = [row for row in rows if row["race_id"] == race_id]
        assert sum(row["p_win"] for row in race) == pytest.approx(1.0)
        assert sum(row["p_top3"] for row in race) == pytest.approx(3.0)


def test_evaluation_reports_directly_scored_race_subsets_and_pools_them() -> None:
    arrays = _arrays()
    test_indexes = [index for index, year in enumerate(arrays.years) if year == 2022]
    incomplete_index, subset_index = test_indexes[:2]
    subset_id = arrays.race_ids[subset_index]
    result = evaluate_pl(
        arrays,
        _settings(),
        race_subsets={
            JRA_FLAT_GRADED_STAKES_V1: frozenset({subset_id}),
            _INCOMPLETE_SUBSET: frozenset({arrays.race_ids[incomplete_index]}),
        },
    )

    folds = cast(list[dict[str, object]], result.report["folds"])
    first, second = folds
    first_subsets = cast(dict[str, object], first["subsets"])
    subset_counts = cast(dict[str, object], first_subsets[JRA_FLAT_GRADED_STAKES_V1])
    assert subset_counts["race_count"] == 1
    assert subset_counts["market_complete_race_count"] == 1
    assert subset_counts["market_incomplete_race_count"] == 0
    assert subset_counts["market"] is not None
    assert subset_counts["market_calibration"] is not None
    assert cast(dict[str, object], second["subsets"])[JRA_FLAT_GRADED_STAKES_V1] is None
    incomplete_counts = cast(dict[str, object], first_subsets[_INCOMPLETE_SUBSET])
    assert incomplete_counts["market_complete_race_count"] == 0
    assert incomplete_counts["market"] is None
    assert incomplete_counts["market_calibration"] is None

    first_variants = cast(dict[str, dict[str, object]], first["variants"])
    subset_report = cast(
        dict[str, object],
        cast(dict[str, object], first_variants["all_columns"]["subsets"])[
            JRA_FLAT_GRADED_STAKES_V1
        ],
    )
    complete_report = cast(dict[str, object], subset_report["market_complete_races"])
    calibration = cast(
        dict[str, dict[str, list[dict[str, object]]]], complete_report["calibration"]
    )
    assert set(calibration) == {"calibrated_model", "market"}
    incomplete_variant = cast(
        dict[str, object],
        cast(dict[str, object], first_variants["all_columns"]["subsets"])[_INCOMPLETE_SUBSET],
    )
    assert incomplete_variant["market_complete_races"] is None

    prediction_rows = [
        row
        for row in result.predictions.to_pylist()
        if row["variant"] == "all_columns"
        and row["test_year"] == 2022
        and row["race_id"] == subset_id
    ]
    assert prediction_rows
    assert all(
        row["in_jra_flat_graded_stakes"] is (row["race_id"] == subset_id)
        for row in result.predictions.to_pylist()
    )
    subset = arrays.subset([subset_index])
    layout = RaceLayout.from_group_sizes(subset.group_sizes.tolist())
    scores = np.asarray([cast(float, row["score"]) for row in prediction_rows])
    temperature = cast(float, prediction_rows[0]["temperature"])
    raw = race_probability_metrics(scores, subset.finish_positions, layout)
    calibrated = race_probability_metrics(
        scores,
        subset.finish_positions,
        layout,
        temperature=temperature,
    )
    market = race_probability_metrics(
        np.log(np.asarray([cast(float, row["market_q"]) for row in prediction_rows])),
        subset.finish_positions,
        layout,
    )
    all_report = cast(dict[str, dict[str, object]], subset_report["all_test_races"])
    raw_summary = all_report["raw"]
    calibrated_summary = all_report["calibrated"]
    comparison = cast(dict[str, dict[str, dict[str, object]]], complete_report["comparison"])
    for metric in COMPARED_METRICS:
        assert raw_summary[metric] == pytest.approx(float(np.mean(getattr(raw, metric))))
        assert calibrated_summary[metric] == pytest.approx(
            float(np.mean(getattr(calibrated, metric)))
        )
        assert comparison["calibrated"][metric]["model_mean"] == pytest.approx(
            float(np.mean(getattr(calibrated, metric)))
        )
        assert comparison["calibrated"][metric]["market_mean"] == pytest.approx(
            float(np.mean(getattr(market, metric)))
        )
    assert sum(cast(int, item["count"]) for item in calibration["calibrated_model"]["win"]) == len(
        scores
    )
    assert sum(cast(int, item["count"]) for item in calibration["market"]["win"]) == len(scores)

    pooled = cast(dict[str, dict[str, object]], result.report["pooled"])
    pooled_subset = cast(
        dict[str, object],
        cast(dict[str, object], pooled["all_columns"]["subsets"])[JRA_FLAT_GRADED_STAKES_V1],
    )
    assert (
        cast(dict[str, dict[str, object]], pooled_subset["all_test_races"])["raw"]["race_count"]
        == 1
    )
    incomplete_pooled = cast(
        dict[str, object],
        cast(dict[str, object], pooled["all_columns"]["subsets"])[_INCOMPLETE_SUBSET],
    )
    assert incomplete_pooled["market_complete_races"] is None


def test_pooled_subset_reports_combine_every_fold_and_match_direct_scoring() -> None:
    arrays = _arrays()
    chosen: list[int] = []
    for year in (2022, 2023):
        indexes = [index for index, value in enumerate(arrays.years) if value == year]
        # The first race of each year lacks one market quote (see the fixture).
        chosen.extend(indexes[:3])
    subset_ids = frozenset(arrays.race_ids[index] for index in chosen)
    result = evaluate_pl(arrays, _settings(), race_subsets={JRA_FLAT_GRADED_STAKES_V1: subset_ids})

    folds = cast(list[dict[str, dict[str, dict[str, object]]]], result.report["folds"])
    fold_counts = [fold["subsets"][JRA_FLAT_GRADED_STAKES_V1] for fold in folds]
    assert [counts["race_count"] for counts in fold_counts] == [3, 3]
    assert [counts["market_complete_race_count"] for counts in fold_counts] == [2, 2]
    pooled = cast(dict[str, dict[str, dict[str, dict[str, object]]]], result.report["pooled"])
    for variant in ("all_columns", "without_market"):
        pooled_subset = pooled[variant]["subsets"][JRA_FLAT_GRADED_STAKES_V1]
        all_races = cast(dict[str, dict[str, object]], pooled_subset["all_test_races"])
        complete = cast(dict[str, object], pooled_subset["market_complete_races"])
        assert all_races["raw"]["race_count"] == 6
        assert complete["race_count"] == 4

        rows = [
            row
            for row in result.predictions.to_pylist()
            if row["variant"] == variant and row["race_id"] in subset_ids
        ]
        assert all(row["in_jra_flat_graded_stakes"] for row in rows)
        raw_values: dict[str, list[float]] = {metric: [] for metric in COMPARED_METRICS}
        calibrated_values: dict[str, list[float]] = {metric: [] for metric in COMPARED_METRICS}
        complete_model: dict[str, list[float]] = {metric: [] for metric in COMPARED_METRICS}
        complete_market: dict[str, list[float]] = {metric: [] for metric in COMPARED_METRICS}
        complete_rows = 0
        for index in chosen:
            race_id = arrays.race_ids[index]
            race_rows = [row for row in rows if row["race_id"] == race_id]
            race = arrays.subset([index])
            layout = RaceLayout.from_group_sizes(race.group_sizes.tolist())
            by_horse = {cast(str, row["horse_id"]): row for row in race_rows}
            ordered = [by_horse[horse] for horse in race.horse_ids]
            scores = np.asarray([cast(float, row["score"]) for row in ordered])
            temperature = cast(float, ordered[0]["temperature"])
            raw = race_probability_metrics(scores, race.finish_positions, layout)
            calibrated = race_probability_metrics(
                scores, race.finish_positions, layout, temperature=temperature
            )
            for metric in COMPARED_METRICS:
                raw_values[metric].append(float(getattr(raw, metric)[0]))
                calibrated_values[metric].append(float(getattr(calibrated, metric)[0]))
            if all(row["market_q"] is not None for row in ordered):
                complete_rows += len(ordered)
                market = race_probability_metrics(
                    np.log(np.asarray([cast(float, row["market_q"]) for row in ordered])),
                    race.finish_positions,
                    layout,
                )
                for metric in COMPARED_METRICS:
                    complete_model[metric].append(float(getattr(calibrated, metric)[0]))
                    complete_market[metric].append(float(getattr(market, metric)[0]))
        comparison = cast(dict[str, dict[str, dict[str, object]]], complete["comparison"])
        for metric in COMPARED_METRICS:
            assert all_races["raw"][metric] == pytest.approx(np.mean(raw_values[metric]))
            assert all_races["calibrated"][metric] == pytest.approx(
                np.mean(calibrated_values[metric])
            )
            assert comparison["calibrated"][metric]["model_mean"] == pytest.approx(
                np.mean(complete_model[metric])
            )
            assert comparison["calibrated"][metric]["market_mean"] == pytest.approx(
                np.mean(complete_market[metric])
            )
        calibration = cast(dict[str, dict[str, list[dict[str, object]]]], complete["calibration"])
        for source in ("calibrated_model", "market"):
            for kind in ("win", "top2", "top3"):
                assert (
                    sum(cast(int, item["count"]) for item in calibration[source][kind])
                    == complete_rows
                )
        # Recompute the pooled win/top-3 tables from the complete races' prediction rows.
        bands = _settings().probability_bands
        model_win: list[float] = []
        model_top3: list[float] = []
        market_win: list[float] = []
        won: list[float] = []
        placed: list[float] = []
        for index in chosen:
            race_rows = [row for row in rows if row["race_id"] == arrays.race_ids[index]]
            if any(row["market_q"] is None for row in race_rows):
                continue
            for row in race_rows:
                model_win.append(cast(float, row["p_win"]))
                model_top3.append(cast(float, row["p_top3"]))
                market_win.append(cast(float, row["market_q"]))
                won.append(float(row["finish_position"] == 1))
                placed.append(float(cast(int, row["finish_position"]) <= 3))
        for kind, source, values, outcomes in (
            ("win", "calibrated_model", model_win, won),
            ("top3", "calibrated_model", model_top3, placed),
            ("win", "market", market_win, won),
        ):
            for position, item in enumerate(calibration[source][kind]):
                lower, upper = bands[position], bands[position + 1]
                last = position == len(bands) - 2
                selected = [
                    (value, outcome)
                    for value, outcome in zip(values, outcomes, strict=True)
                    if lower <= value and (value <= upper if last else value < upper)
                ]
                assert item["count"] == len(selected)
                if selected:
                    assert item["mean_prediction"] == pytest.approx(
                        np.mean([value for value, _ in selected])
                    )
                    assert item["observed_rate"] == pytest.approx(
                        np.mean([outcome for _, outcome in selected])
                    )


def test_evaluation_requires_the_predictions_column_subset() -> None:
    with pytest.raises(ValueError, match=JRA_FLAT_GRADED_STAKES_V1):
        evaluate_pl(_arrays(), _settings(), race_subsets={"other": frozenset[str]()})


def test_single_temperature_mode_matches_omitted_mode() -> None:
    arrays = _arrays()
    implicit = evaluate_pl(arrays, _settings(), race_subsets=_NO_GRADED_RACES)
    explicit = evaluate_pl(
        arrays,
        _settings(
            variants=(
                PLVariant("all_columns", temperature_mode="single"),
                PLVariant("without_market", ("market_feature",), temperature_mode="single"),
            )
        ),
        race_subsets=_NO_GRADED_RACES,
    )

    assert explicit.report == implicit.report
    assert explicit.predictions.equals(implicit.predictions)
    for fold in cast(list[dict[str, object]], implicit.report["folds"]):
        variants = cast(dict[str, dict[str, object]], fold["variants"])
        assert all(item["stage_temperatures"] is None for item in variants.values())


def test_per_stage_variant_uses_stage_temperatures_for_calibrated_outputs() -> None:
    arrays = _arrays()
    progress: list[Mapping[str, object]] = []
    result = evaluate_pl(
        arrays,
        _settings(
            variants=(
                PLVariant("single", temperature_mode="single"),
                PLVariant("per_stage", temperature_mode="per_stage"),
            )
        ),
        race_subsets=_NO_GRADED_RACES,
        progress=progress.append,
    )

    folds = cast(list[dict[str, object]], result.report["folds"])
    for fold in folds:
        variants = cast(dict[str, dict[str, object]], fold["variants"])
        single, per_stage = variants["single"], variants["per_stage"]
        for name in ("feature_names", "best_iteration", "best_valid_nll", "temperature"):
            assert per_stage[name] == single[name]
        assert (
            cast(dict[str, object], per_stage["all_test_races"])["raw"]
            == cast(dict[str, object], single["all_test_races"])["raw"]
        )
        calibrations = cast(list[dict[str, object]], per_stage["stage_temperatures"])
        assert [calibration["stage"] for calibration in calibrations] == [1, 2, 3]
        assert all(
            set(calibration)
            == {"stage", "temperature", "raw_valid_nll", "calibrated_valid_nll", "at_bound"}
            for calibration in calibrations
        )

        rows = [
            row
            for row in result.predictions.to_pylist()
            if row["variant"] == "per_stage" and row["test_year"] == fold["test_year"]
        ]
        indexes = [index for index, year in enumerate(arrays.years) if year == fold["test_year"]]
        expected = arrays.subset(indexes)
        layout = RaceLayout.from_group_sizes(expected.group_sizes.tolist())
        temperatures = StageTemperatures(
            cast(float, rows[0]["stage1_temperature"]),
            cast(float, rows[0]["stage2_temperature"]),
            cast(float, rows[0]["stage3_temperature"]),
        )
        assert [calibration["temperature"] for calibration in calibrations] == [
            temperatures.first,
            temperatures.second,
            temperatures.third,
        ]
        scores = np.asarray([cast(float, row["score"]) for row in rows])
        metrics = race_probability_metrics(
            scores, expected.finish_positions, layout, temperature=temperatures
        )
        marginals = top3_marginal_probabilities(scores, layout, temperature=temperatures)
        calibrated = cast(dict[str, object], per_stage["all_test_races"])["calibrated"]
        for metric in COMPARED_METRICS:
            assert cast(dict[str, object], calibrated)[metric] == pytest.approx(
                float(np.mean(getattr(metrics, metric)))
            )
        for column, values in (
            ("p_win", marginals.win),
            ("p_top2", marginals.top2),
            ("p_top3", marginals.top3),
        ):
            np.testing.assert_allclose([row[column] for row in rows], values, rtol=0.0, atol=1e-12)
        single_rows = [
            row
            for row in result.predictions.to_pylist()
            if row["variant"] == "single" and row["test_year"] == fold["test_year"]
        ]
        assert [row["score"] for row in rows] == [row["score"] for row in single_rows]
        assert [row["horse_id"] for row in rows] == [row["horse_id"] for row in single_rows]

    stage_progress = [item for item in progress if item["variant"] == "per_stage"]
    assert stage_progress
    assert all(
        {"stage1_temperature", "stage2_temperature", "stage3_temperature"} <= set(item)
        for item in stage_progress
    )
    assert all(
        not {"stage1_temperature", "stage2_temperature", "stage3_temperature"} & set(item)
        for item in progress
        if item["variant"] == "single"
    )


def test_test_finishing_positions_change_only_metrics() -> None:
    arrays = _arrays()
    reversed_test = arrays.finish_positions.copy()
    offsets = np.concatenate(([0], np.cumsum(arrays.group_sizes)))
    for race, year in enumerate(arrays.years):
        if year == 2023:
            start, stop = offsets[race], offsets[race + 1]
            reversed_test[start:stop] = stop - start + 1 - reversed_test[start:stop]
    changed = replace(arrays, finish_positions=reversed_test)
    settings = _settings(
        test_years=(2023,),
        variants=(
            PLVariant("all_columns"),
            PLVariant("without_market", ("market_feature",)),
            PLVariant("per_stage", temperature_mode="per_stage"),
        ),
    )
    race_subsets = {
        JRA_FLAT_GRADED_STAKES_V1: frozenset(
            race_id
            for race_id, year in zip(arrays.race_ids, arrays.years, strict=True)
            if year == 2023
        )
    }

    original = evaluate_pl(arrays, settings, race_subsets=race_subsets)
    altered = evaluate_pl(changed, settings, race_subsets=race_subsets)

    for name in (
        "score",
        "p_win",
        "p_top2",
        "p_top3",
        "temperature",
        "stage1_temperature",
        "stage2_temperature",
        "stage3_temperature",
        "in_jra_flat_graded_stakes",
    ):
        np.testing.assert_array_equal(
            original.predictions.column(name).to_numpy(),
            altered.predictions.column(name).to_numpy(),
        )
    original_fold = cast(dict[str, object], cast(list[object], original.report["folds"])[0])
    altered_fold = cast(dict[str, object], cast(list[object], altered.report["folds"])[0])
    original_variants = cast(dict[str, dict[str, object]], original_fold["variants"])
    altered_variants = cast(dict[str, dict[str, object]], altered_fold["variants"])
    for variant in ("all_columns", "without_market", "per_stage"):
        before = original_variants[variant]
        after = altered_variants[variant]
        assert before["best_iteration"] == after["best_iteration"]
        assert before["temperature"] == after["temperature"]
        assert before["stage_temperatures"] == after["stage_temperatures"]
        assert before["all_test_races"] != after["all_test_races"]
    original_subsets = cast(dict[str, dict[str, object]], original_fold["subsets"])
    altered_subsets = cast(dict[str, dict[str, object]], altered_fold["subsets"])
    assert original_subsets[JRA_FLAT_GRADED_STAKES_V1]["race_count"] == 60
    assert altered_subsets[JRA_FLAT_GRADED_STAKES_V1]["race_count"] == 60


def test_variants_must_exclude_known_columns_and_keep_one_feature() -> None:
    arrays = _arrays()

    with pytest.raises(ValueError, match="unknown columns"):
        evaluate_pl(
            arrays,
            _settings(variants=(PLVariant("bad", ("missing",)),)),
            race_subsets=_NO_GRADED_RACES,
        )
    with pytest.raises(ValueError, match="no feature"):
        evaluate_pl(
            arrays,
            _settings(variants=(PLVariant("empty", ("signal", "noise", "market_feature")),)),
            race_subsets=_NO_GRADED_RACES,
        )
    with pytest.raises(ValueError, match="unique"):
        _settings(variants=(PLVariant("same"), PLVariant("same")))
    with pytest.raises(ValueError, match="temperature_mode"):
        _settings(
            variants=(
                PLVariant(
                    "bad_mode",
                    temperature_mode=cast(Literal["single", "per_stage"], "invalid"),
                ),
            )
        )
    for score_mode in ("invalid", None, ["shared"]):
        with pytest.raises(ValueError, match="score_mode"):
            _settings(
                variants=(
                    PLVariant(
                        "bad_score_mode",
                        score_mode=cast(
                            Literal["shared", "first_stage_offset", "first_third_stage_offsets"],
                            score_mode,
                        ),
                    ),
                )
            )


def test_shared_score_mode_matches_omitted_mode_and_persists_zero_offsets() -> None:
    arrays = _arrays()
    implicit = evaluate_pl(arrays, _settings(), race_subsets=_NO_GRADED_RACES)
    explicit = evaluate_pl(
        arrays,
        _settings(
            variants=(
                PLVariant("all_columns", score_mode="shared"),
                PLVariant("without_market", ("market_feature",), score_mode="shared"),
            )
        ),
        race_subsets=_NO_GRADED_RACES,
    )

    assert explicit.report == implicit.report
    assert explicit.predictions.equals(implicit.predictions)
    assert [
        item["score_mode"] for item in cast(list[dict[str, object]], implicit.report["variants"])
    ] == [
        "shared",
        "shared",
    ]
    assert np.all(implicit.predictions["first_stage_offset"].to_numpy() == 0.0)
    assert np.all(implicit.predictions["third_stage_offset"].to_numpy() == 0.0)


@pytest.mark.parametrize("score_mode", ["first_stage_offset", "first_third_stage_offsets"])
@pytest.mark.parametrize("temperature_mode", ["single", "per_stage"])
def test_stage_offset_variants_reproduce_raw_and_calibrated_predictions(
    score_mode: Literal["first_stage_offset", "first_third_stage_offsets"],
    temperature_mode: Literal["single", "per_stage"],
) -> None:
    arrays = _arrays()
    result = evaluate_pl(
        arrays,
        _settings(
            variants=(
                PLVariant(
                    "offset",
                    temperature_mode=temperature_mode,
                    score_mode=score_mode,
                ),
            )
        ),
        race_subsets=_NO_GRADED_RACES,
    )

    assert cast(list[dict[str, object]], result.report["variants"])[0]["score_mode"] == score_mode
    for fold in cast(list[dict[str, object]], result.report["folds"]):
        rows = [
            row
            for row in result.predictions.to_pylist()
            if row["variant"] == "offset" and row["test_year"] == fold["test_year"]
        ]
        indexes = [index for index, year in enumerate(arrays.years) if year == fold["test_year"]]
        expected = arrays.subset(indexes)
        layout = RaceLayout.from_group_sizes(expected.group_sizes.tolist())
        scores = StageScores.from_stage_offsets(
            [cast(float, row["score"]) for row in rows],
            [cast(float, row["first_stage_offset"]) for row in rows],
            [cast(float, row["third_stage_offset"]) for row in rows],
        )
        temperatures = StageTemperatures(
            cast(float, rows[0]["stage1_temperature"]),
            cast(float, rows[0]["stage2_temperature"]),
            cast(float, rows[0]["stage3_temperature"]),
        )
        raw = race_probability_metrics(scores, expected.finish_positions, layout)
        calibrated = race_probability_metrics(
            scores, expected.finish_positions, layout, temperature=temperatures
        )
        marginals = top3_marginal_probabilities(scores, layout, temperature=temperatures)
        fold_variant = cast(dict[str, object], cast(dict[str, object], fold["variants"])["offset"])
        # The temperatures are fitted on the validation StageScores (ADR-056 D3): their
        # temperature-1 NLL equals the early-stopping NLL of the same booster.
        best_valid_nll = cast(float, fold_variant["best_valid_nll"])
        single = cast(dict[str, object], fold_variant["temperature"])
        assert single["raw_valid_nll"] == pytest.approx(best_valid_nll, rel=1e-9)
        if temperature_mode == "per_stage":
            stages = cast(list[dict[str, object]], fold_variant["stage_temperatures"])
            assert sum(cast(float, stage["raw_valid_nll"]) for stage in stages) == pytest.approx(
                best_valid_nll, rel=1e-9
            )
        summaries = cast(dict[str, dict[str, object]], fold_variant["all_test_races"])
        for name in COMPARED_METRICS:
            assert summaries["raw"][name] == pytest.approx(float(np.mean(getattr(raw, name))))
            assert summaries["calibrated"][name] == pytest.approx(
                float(np.mean(getattr(calibrated, name)))
            )
        np.testing.assert_allclose([row["p_win"] for row in rows], marginals.win, atol=1e-12)
        np.testing.assert_allclose([row["p_top2"] for row in rows], marginals.top2, atol=1e-12)
        np.testing.assert_allclose([row["p_top3"] for row in rows], marginals.top3, atol=1e-12)
        if score_mode == "first_stage_offset":
            assert all(row["third_stage_offset"] == 0.0 for row in rows)


def test_stage_offset_test_finishing_positions_change_only_metrics() -> None:
    arrays = _arrays()
    changed_positions = arrays.finish_positions.copy()
    offsets = np.concatenate(([0], np.cumsum(arrays.group_sizes)))
    for race, year in enumerate(arrays.years):
        if year == 2023:
            start, stop = offsets[race], offsets[race + 1]
            changed_positions[start:stop] = stop - start + 1 - changed_positions[start:stop]
    settings = _settings(
        test_years=(2023,),
        variants=(
            PLVariant("first", temperature_mode="per_stage", score_mode="first_stage_offset"),
            PLVariant(
                "first_third",
                temperature_mode="per_stage",
                score_mode="first_third_stage_offsets",
            ),
        ),
    )
    race_subsets = {JRA_FLAT_GRADED_STAKES_V1: frozenset(arrays.race_ids[-60:])}

    original = evaluate_pl(arrays, settings, race_subsets=race_subsets)
    altered = evaluate_pl(
        replace(arrays, finish_positions=changed_positions), settings, race_subsets=race_subsets
    )

    for name in (
        "score",
        "first_stage_offset",
        "third_stage_offset",
        "p_win",
        "p_top2",
        "p_top3",
        "temperature",
        "stage1_temperature",
        "stage2_temperature",
        "stage3_temperature",
    ):
        np.testing.assert_array_equal(
            original.predictions[name].to_numpy(), altered.predictions[name].to_numpy()
        )
    original_variants = cast(
        dict[str, dict[str, object]],
        cast(list[dict[str, object]], original.report["folds"])[0]["variants"],
    )
    altered_variants = cast(
        dict[str, dict[str, object]],
        cast(list[dict[str, object]], altered.report["folds"])[0]["variants"],
    )
    for variant in ("first", "first_third"):
        assert (
            original_variants[variant]["best_iteration"]
            == altered_variants[variant]["best_iteration"]
        )
        assert (
            original_variants[variant]["best_valid_nll"]
            == altered_variants[variant]["best_valid_nll"]
        )
        assert original_variants[variant]["temperature"] == altered_variants[variant]["temperature"]
        assert (
            original_variants[variant]["stage_temperatures"]
            == altered_variants[variant]["stage_temperatures"]
        )
