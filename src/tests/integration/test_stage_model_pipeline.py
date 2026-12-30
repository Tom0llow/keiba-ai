"""Tests for the values, the yearly check and the final artifact on really trained models."""

import hashlib
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pyarrow.parquet as pq
import pytest
from typer.testing import CliRunner

from cli.stage_inputs import (
    read_combination_inputs,
    read_stage_inputs,
    read_stage_predictions,
)
from configuration.betting_rule import load_rule_check_config, load_rule_fit_config
from configuration.stage_models import load_final_training_config
from data.loader.file_hash import file_sha256
from main import app
from make_datamart.tables.asof import read_asof_features, read_asof_quinella
from models.artifacts.stage_model import BOOSTERS, StageModelArtifact, read_stage_model
from models.dataset.combination_arrays import POOLS, QuinellaQuotes
from models.dataset.stage_arrays import StageInputs
from models.experiments.combination_odds import (
    FEATURE_COLUMNS,
    CombinationInputs,
    pool_rows,
    predict_odds,
)
from models.experiments.stage_final_fit import fit_final_models
from models.experiments.stage_models import predict_places, predict_winner
from models.serialization.betting_rule import check_values_manifest
from models.serialization.combination_arrays import quinella_quotes_from_table
from models.serialization.stage_predictions import StagePredictions, predictions_of_years
from tests.stage_fixtures import (
    ALL_FEATURES,
    StageWorld,
    stage_world,
    with_features,
    write_datamart,
)

pytestmark = pytest.mark.integration
runner = CliRunner()
CONFIGS = Path(__file__).resolve().parents[3] / "configs"
FIRST_YEAR, PURCHASE_YEAR = 2008, 2015
TREE = ("lightgbm.min_data_in_leaf=20", "lightgbm.num_leaves=4", "lightgbm.num_threads=1")
STAGE_NAMES = ("winner", "final_win_odds", "second", "third")
ROUNDS = ("num_boost_round=6", "early_stopping_rounds=3")
FIT = [f"purchase_year={PURCHASE_YEAR}", "first_fit_year=2013", "scale_years=1"]
FIRST_FREEZE = "first_freeze_at='2015-01-04T15:00:00+09:00'"
# The race day could not have predicted this race of the purchase year.
HELD = {
    "race_id": f"{PURCHASE_YEAR}060705010199",
    "stage": "freeze",
    "reason": "conflicting_publications",
}
type Pinned = tuple[Path, str]


@dataclass(frozen=True)
class Seeded:
    """Hold the published predictions and rule values of one training seed."""

    stages: Pinned
    odds: Pinned
    values: Pinned

    def pins(self, datamart: Pinned) -> list[str]:
        """Return the overrides that name the inputs of the values."""
        return [
            *_pin("datamart", datamart),
            *_pin("stage_predictions", self.stages),
            *_pin("combination_odds", self.odds),
        ]


def _pin(name: str, pinned: Pinned) -> list[str]:
    path, digest = pinned
    return [f"{name}_path={path.as_posix()}", f"{name}_manifest_sha256='{digest}'"]


def _run(command: str, output: Path, group: str, config: str, *overrides: str) -> tuple[int, str]:
    options = [part for item in overrides for part in ("--override", item)]
    result = runner.invoke(
        app,
        [
            *("model", command, "--output", str(output), "--config-dir", str(CONFIGS / group)),
            *("--config-name", config, *options),
        ],
    )
    return result.exit_code, result.stdout + result.stderr


def _published(command: str, output: Path, group: str, config: str, *overrides: str) -> Pinned:
    code, text = _run(command, output, group, config, *overrides)
    assert code == 0, text
    return output, file_sha256(output / "manifest.json")


def _seeded(root: Path, datamart: Pinned, seed: int, *extra: str) -> Seeded:
    """Train the small models of one seed and fit its values.

    With ``extra`` options the predictions stop before the purchase year.
    """
    last_year = PURCHASE_YEAR - 1 if extra else PURCHASE_YEAR
    stages = _published(
        "predict-stages-yearly",
        root / f"stages-{seed}-{last_year}",
        "stage_models",
        "predict",
        *_pin("datamart", datamart),
        f"winner_train_start_year={FIRST_YEAR}",
        "winner_first_year=2010",
        "stage_first_year=2012",
        f"last_year={last_year}",
        *(f"{n}.{o}" for n in STAGE_NAMES for o in (*TREE, *ROUNDS, f"lightgbm.seed={seed}")),
    )
    odds = _published(
        "predict-combination-odds-yearly",
        root / f"odds-{seed}-{last_year}",
        "combination_odds",
        "predict",
        *_pin("datamart", datamart),
        *_pin("stage_predictions", stages),
        f"last_year={last_year}",
        "trio.max_rows_per_year=2000",
        *(f"{n}.{o}" for n in POOLS for o in (*TREE, *ROUNDS, f"lightgbm.seed={seed}")),
    )
    values = _published(
        "fit-betting-rule",
        root / f"values-{seed}-{last_year}",
        "betting_rule",
        "fit",
        *Seeded(stages, odds, stages).pins(datamart),
        *FIT,
        *extra,
    )
    return Seeded(stages, odds, values)


@pytest.fixture(scope="module")
def world() -> StageWorld:
    """Return races whose ``cls`` tells the hidden strength, but only from 2010 on.

    The winner model trains on the years without it as well, the later models never do.
    """
    world = stage_world(
        range(FIRST_YEAR, PURCHASE_YEAR + 1),
        races_per_year=60,
        sizes=(8, 9, 8, 6),
        feature_names=ALL_FEATURES,
    )
    features = world.inputs.features.copy()
    early = np.repeat(world.inputs.years < 2010, world.inputs.sizes)
    hidden = features[:, ALL_FEATURES.index("ug")]
    features[:, ALL_FEATURES.index("cls")] = np.where(early, np.nan, hidden)
    return with_features(world, features)


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("pipeline")


@pytest.fixture(scope="module")
def datamart(root: Path, world: StageWorld) -> Pinned:
    return write_datamart(root / "asof", world, held=[HELD])


@pytest.fixture(scope="module")
def seeds(root: Path, datamart: Pinned) -> dict[int, Seeded]:
    return {seed: _seeded(root, datamart, seed) for seed in (3, 4)}


@pytest.fixture(scope="module")
def upcoming(root: Path, datamart: Pinned) -> Seeded:
    """Return predictions that stop before the purchase year, as in the days before it starts."""
    return _seeded(root, datamart, 3, FIRST_FREEZE)


def _manifest(pinned: Pinned) -> dict[str, Any]:
    content: dict[str, Any] = json.loads((pinned[0] / "manifest.json").read_text("utf-8"))
    return content


def _shape(text: str) -> list[str]:
    """Return every printed line, sorted, with its numbers and digests masked."""
    masked = re.sub(r"\b[0-9a-f]{64}\b", "<digest>", text)
    return sorted(re.sub(r"=[0-9.]+(?= |$)", "=<n>", line) for line in masked.splitlines())


def _without_results(pinned: Pinned, copy: Path) -> Pinned:
    """Copy a datamart and break the result files of the purchase year."""
    shutil.copytree(pinned[0], copy)
    for name in ("labels", "combinations"):
        (copy / f"year={PURCHASE_YEAR}" / f"{name}.parquet").write_bytes(b"closed")
    return copy, pinned[1]


def _rules(pinned: Pinned) -> dict[str, Any]:
    manifest = _manifest(pinned)
    return {name: manifest[name] for name in ("sided_rule", "uniform_rule", "years")}


def test_fitting_keeps_the_purchase_year_closed_and_reports_no_return(
    datamart: Pinned, seeds: dict[int, Seeded], tmp_path: Path
) -> None:
    closed = _without_results(datamart, tmp_path / "closed")
    output = tmp_path / "values"
    code, text = _run(
        "fit-betting-rule", output, "betting_rule", "fit", *seeds[3].pins(closed), *FIT
    )
    assert code == 0, text
    assert _shape(text) == [
        "Fitted betting rules: purchase_year=<n> seed=<n> races=<n> manifest_sha256=<digest>",
        "phase=fit races=<n> seconds=<n>",
        "phase=read races=<n> seconds=<n>",
    ]
    assert [item.name for item in output.iterdir()] == ["manifest.json"]
    fresh = (output, file_sha256(output / "manifest.json"))
    assert _rules(fresh) == _rules(seeds[3].values)
    manifest = _manifest(fresh)
    # Nothing in the values may say what the tickets of a year returned.
    assert set(manifest) == {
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
    rule_keys = {"curves", "strength_floor", "scale_yen", "spending_yen"}
    assert set(manifest["sided_rule"]) == set(manifest["uniform_rule"]) == rule_keys
    assert set(manifest["years"][0]) == {"year", "sided_curves", "uniform_curves", "counts"}
    assert manifest["inputs"]["seed"] == 3
    assert manifest["inputs"]["datamart"]["manifest_sha256"] == datamart[1]
    assert manifest["first_freeze_at"] == "2015-01-04T06:00:00+00:00"
    _, rules = check_values_manifest(manifest)
    assert rules.purchase_year == PURCHASE_YEAR
    assert rules.sided.scale_yen == manifest["sided_rule"]["scale_yen"]
    assert rules.uniform.strength_floor == manifest["uniform_rule"]["strength_floor"]


def _check_options(seeds: dict[int, Seeded], order: tuple[int, ...] = (3, 4)) -> list[str]:
    runs = ",".join(
        f"{{values_path:'{seeds[seed].values[0].as_posix()}',"
        f"values_manifest_sha256:'{seeds[seed].values[1]}'}}"
        for seed in order
    )
    return [
        f"purchase_year={PURCHASE_YEAR}",
        "seeds=[3,4]",
        "minimum_passing_seeds=2",
        "bootstrap.resamples=20",
        f"runs=[{runs}]",
    ]


def _check(output: Path, *overrides: str) -> tuple[int, str]:
    return _run("evaluate-betting-rule", output, "betting_rule", "confirm", *overrides)


def test_the_check_reports_every_seed_and_publishes_its_rows(
    datamart: Pinned, seeds: dict[int, Seeded], tmp_path: Path
) -> None:
    output = tmp_path / "check"
    code, text = _check(output, *_check_options(seeds))
    assert code == 0, text
    assert _shape(text) == [
        "Checked betting rules: purchase_year=<n> seeds=<n> races=<n> report_sha256=<digest>",
        "phase=publish seconds=<n>",
        *["phase=read seed=<n> seconds=<n>"] * 2,
    ]
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert f"report_sha256={file_sha256(output / 'report.json')}" in text
    assert (report["format"], report["format_version"]) == ("betting_rule_evaluation", 1)
    assert report["races"]["evaluated"] == 45
    assert report["races"]["fewer_than_eight_runners"] == 15
    # Only the purchase year has a held race, which must not look like another datamart.
    assert report["races"]["held_without_input"] == {"conflicting_publications": 1}
    assert "held_races" not in report["inputs"]["datamart"]
    assert [row["seed"] for row in report["criterion"]["by_seed"]] == [3, 4]
    recoveries = [row["recovery_rate"] for row in report["criterion"]["by_seed"]]
    assert recoveries[0] != recoveries[1]
    assert report["inputs"]["datamart"]["manifest_sha256"] == datamart[1]
    assert [run["values_manifest_sha256"] for run in report["inputs"]["runs"]] == [
        seeds[3].values[1],
        seeds[4].values[1],
    ]
    assert "seed" not in report["inputs"]["definition"]["winner"]["lightgbm"]
    assert any("does not prove" in line for line in report["limitations"])
    for name, entry in report["files"].items():
        assert entry["sha256"] == file_sha256(output / name)
    bets = pq.read_table(output / "bets.parquet").to_pylist()
    for rule in ("adr063", "adr061"):
        for row in report["rules"][rule]:
            own = [b for b in bets if (b["rule"], b["seed"]) == (rule, row["seed"])]
            assert sum(bet["stake_yen"] for bet in own) == row["stake_yen"]
    tickets = pq.read_table(output / "tickets.parquet")
    assert tickets.num_rows == report["seed_spread"]["tickets"]
    assert all(len(values) == 2 for values in tickets["probabilities"].to_pylist())


def test_a_race_held_for_its_winner_stops_the_command(
    seeds: dict[int, Seeded], tmp_path: Path
) -> None:
    held = ({**HELD, "stage": "result", "reason": "winner_without_quote"},)

    def with_held(*arguments: Any, **options: Any) -> Any:
        return replace(read_asof_features(*arguments, **options), held=held)

    with patch("make_datamart.tables.asof.read_asof_features", side_effect=with_held):
        code, text = _check(tmp_path / "check", *_check_options(seeds))
    assert (code, "its winner had no price at freeze" in text) == (1, True), text
    assert not (tmp_path / "check").exists()


def _with_value(*path: str, value: object) -> Callable[[dict[str, Any]], None]:
    def change(manifest: dict[str, Any]) -> None:
        for key in path[:-1]:
            manifest = manifest[key]
        manifest[path[-1]] = value

    return change


def test_runs_that_do_not_belong_together_stop_before_a_result_is_opened(
    world: StageWorld, seeds: dict[int, Seeded], tmp_path: Path
) -> None:
    def changed(name: str, change: Callable[[dict[str, Any]], None]) -> Seeded:
        copy = tmp_path / name
        copy.mkdir()
        manifest = _manifest(seeds[4].values)
        change(manifest)
        (copy / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return replace(seeds[4], values=(copy, file_sha256(copy / "manifest.json")))

    _, other = write_datamart(tmp_path / "other", world, snapshot_id="two")
    cases = {
        "another purchase year": _with_value("purchase_year", value=2014),
        "other constants": _with_value("constants", "main_share", value=0.7),
        "fitted on other inputs": _with_value("inputs", "datamart", "manifest_sha256", value=other),
        "made from another datamart": _with_value(
            "config", "datamart_manifest_sha256", value=other
        ),
        "definition or fit window": _with_value("config", "first_fit_year", value=2012),
    }
    opened = AssertionError("a result was opened")
    with patch("cli.betting_rule.read_race_results", side_effect=opened):
        for number, (message, change) in enumerate(cases.items()):
            last = changed(str(number), change)
            code, text = _check(tmp_path / "out", *_check_options({3: seeds[3], 4: last}))
            assert (code, message in text) == (1, True), (message, text)
        # The seeds of the settings name another run than the values given for them.
        code, text = _check(tmp_path / "out", *_check_options(seeds, order=(4, 3)))
        assert (code, "values of seed 3 were fitted on other inputs" in text) == (1, True), text
        # The same mistake with a relabelled manifest still shows in the training settings.
        relabelled = changed("relabelled", _with_value("inputs", "seed", value=3))
        code, text = _check(tmp_path / "out", *_check_options({3: relabelled, 4: seeds[4]}))
        assert (code, "trained with another seed" in text) == (1, True), text
    assert not (tmp_path / "out").exists()


def _train(output: Path, datamart: Pinned, seeded: Seeded, *extra: str) -> tuple[int, str]:
    return _run(
        "train-stage-models",
        output,
        "stage_models",
        "final",
        *seeded.pins(datamart),
        *_pin("rule_values", seeded.values),
        f"purchase_year={PURCHASE_YEAR}",
        *extra,
    )


@pytest.fixture(scope="module")
def artifact(root: Path, datamart: Pinned, seeds: dict[int, Seeded]) -> Pinned:
    """Return the artifact of seed 3, trained while the results of its year are closed."""
    closed = _without_results(datamart, root / "closed")
    output = root / "artifact"
    code, text = _train(output, closed, seeds[3])
    assert code == 0, text
    fields = " ".join(f"{name}_iterations=<n>" for name in BOOSTERS)
    assert _shape(text) == [
        "Trained stage models: purchase_year=<n> seed=<n> manifest_sha256=<digest>",
        f"phase=fit {fields} seconds=<n>",
        "phase=publish seconds=<n>",
        "phase=read races=<n> rows=<n> seconds=<n>",
    ]
    return output, file_sha256(output / "manifest.json")


def _quinella(datamart: Pinned, inputs: StageInputs) -> QuinellaQuotes:
    table = read_asof_quinella(
        datamart[0], manifest_sha256=datamart[1], years=[PURCHASE_YEAR], quote_cutoff_minutes=5
    )
    return quinella_quotes_from_table(table, inputs.race_ids, inputs.sizes)


def _read(pinned: Pinned) -> StageModelArtifact:
    return read_stage_model(pinned[0], expected_manifest_sha256=pinned[1])


def test_an_artifact_predicts_exactly_what_the_walk_forward_did(
    datamart: Pinned, seeds: dict[int, Seeded], artifact: Pinned
) -> None:
    loaded = _read(artifact)
    models = loaded.models
    path, digest = datamart
    inputs, _ = read_stage_inputs(path, digest, [PURCHASE_YEAR])
    loaded.require_inputs(inputs, _quinella(datamart, inputs))
    races = np.arange(len(inputs.race_ids))
    winner = predict_winner(inputs, races, models.winner)
    places = predict_places(inputs, races, winner, models.places)
    manifest, everything, _ = read_stage_predictions(*seeds[3].stages)
    saved = predictions_of_years(everything, PURCHASE_YEAR, PURCHASE_YEAR)
    np.testing.assert_array_equal(winner.log_win, saved.log_win)
    np.testing.assert_array_equal(winner.final_win_odds, saved.final_win_odds)
    np.testing.assert_array_equal(places.win, saved.win)
    np.testing.assert_array_equal(places.third_scores, saved.third_scores)
    for mine, expected in zip(places.second_scores, saved.second_scores, strict=True):
        assert expected is not None
        np.testing.assert_array_equal(mine, expected)

    exponents = (models.places.market_second_exponent, models.places.market_third_exponent)
    joined, _ = read_combination_inputs(
        {"datamart_path": str(path), "datamart_manifest_sha256": digest},
        manifest,
        "datamart",
        saved,
        (PURCHASE_YEAR, PURCHASE_YEAR),
        {PURCHASE_YEAR: exponents},
        FEATURE_COLUMNS,
    )
    fresh = StagePredictions(
        saved.race_ids,
        saved.years,
        saved.offsets,
        saved.horse_ids,
        saved.horse_numbers,
        winner.log_market_share,
        winner.log_win,
        winner.final_win_odds,
        places.win,
        places.third_scores,
        places.second_scores,
    )
    rows = pool_rows(
        CombinationInputs(joined.stage, fresh, joined.quinella, joined.market_exponents), races
    )
    table = pq.read_table(seeds[3].odds[0] / "predictions.parquet").to_pylist()
    of_year = {row["race_id"]: row for row in table if row["test_year"] == PURCHASE_YEAR}
    fold = _manifest(seeds[3].odds)["folds"][-1]
    for pool in POOLS:
        model = models.odds[pool]
        values = rows[pool].restore(predict_odds(pool, model.booster, rows[pool].features))
        for race, odds in zip(rows[pool].races.tolist(), values, strict=True):
            if inputs.sizes[race] >= 8:
                assert odds.tolist() == of_year[inputs.race_ids[race]][f"{pool}_odds"]
        assert list(model.payout_ratio.ratios) == fold["pools"][pool]["payout_ratio"]["ratios"]
    assert models.trio_blend.model == fold["trio_blend"]["model"]
    assert models.trio_blend.market == fold["trio_blend"]["market"]


def test_an_artifact_made_before_the_year_starts_is_the_same(
    datamart: Pinned,
    seeds: dict[int, Seeded],
    upcoming: Seeded,
    artifact: Pinned,
    tmp_path: Path,
) -> None:
    assert _rules(upcoming.values) == _rules(seeds[3].values)
    output = tmp_path / "early"
    code, text = _train(output, datamart, upcoming)
    assert code == 0, text
    for name in BOOSTERS:
        file = f"{name}.txt"
        assert (output / file).read_bytes() == (artifact[0] / file).read_bytes(), name
    early, late = _manifest((output, "")), _manifest(artifact)
    for name in ("coefficients", "odds", "trio_blend", "features", "label_usable_through"):
        assert early[name] == late[name], name
    cases = [
        (seeds[3], [FIRST_FREEZE], "exactly when the predictions stop before"),
        (upcoming, [], "exactly when the predictions stop before"),
        (upcoming, ["first_freeze_at='2015-01-04'"], "ISO 8601 time with an offset"),
        (upcoming, ["first_freeze_at='2014-01-04T15:00:00+09:00'"], "lie in the purchase year"),
        (upcoming, ["first_freeze_at='2016-01-04T15:00:00+09:00'"], "lie in the purchase year"),
    ]
    for seeded, extra, message in cases:
        options = [*seeded.pins(datamart), *FIT, *extra]
        code, text = _run("fit-betting-rule", tmp_path / "values", "betting_rule", "fit", *options)
        assert (code, message in text) == (1, True), text


def test_an_artifact_guards_its_inputs_and_holds_no_loss(
    datamart: Pinned, artifact: Pinned, seeds: dict[int, Seeded]
) -> None:
    loaded = _read(artifact)
    assert sorted(item.name for item in artifact[0].iterdir()) == sorted(
        ["manifest.json", "betting_rule.json", *(f"{name}.txt" for name in BOOSTERS)]
    )
    values = (seeds[3].values[0] / "manifest.json").read_bytes()
    assert (artifact[0] / "betting_rule.json").read_bytes() == values
    assert loaded.rules.sided.scale_yen == _rules(seeds[3].values)["sided_rule"]["scale_yen"]
    for name in ("manifest.json", *(f"{name}.txt" for name in BOOSTERS)):
        text = (artifact[0] / name).read_text(encoding="utf-8")
        assert not re.search(r"best_score|valid_0|\bloss\b", text), name
    first = datetime(2015, 1, 4, 6, tzinfo=UTC)
    loaded.require_freeze(first)
    with pytest.raises(ValueError, match="before the purchase year"):
        loaded.require_freeze(first - timedelta(minutes=1))
    # The purchase year ends with the Japanese calendar year.
    loaded.require_freeze(datetime(2015, 12, 31, 14, 59, tzinfo=UTC))
    with pytest.raises(ValueError, match="after the purchase year"):
        loaded.require_freeze(datetime(2015, 12, 31, 15, 0, tzinfo=UTC))
    with pytest.raises(ValueError, match="time zone"):
        loaded.require_freeze(datetime(2015, 1, 4, 6))

    inputs, _ = read_stage_inputs(*datamart, [PURCHASE_YEAR])
    # ``early_rel`` is missing in every year. ``cls`` is missing in the first two only, so
    # the winner trees can read its gaps and the later ones cannot.
    required = loaded.models.required_columns
    assert "cls" in required
    assert "early_rel" not in required
    features = inputs.features.copy()
    features[5, ALL_FEATURES.index("early_rel")] = np.nan
    quotes = _quinella(datamart, inputs)
    loaded.require_inputs(replace(inputs, features=features), quotes)
    features[5, ALL_FEATURES.index("cls")] = np.nan
    with pytest.raises(ValueError, match=r"the trees need: \['cls'\]"):
        loaded.require_inputs(replace(inputs, features=features), quotes)
    odds = [values.copy() for values in quotes.odds]
    odds[3][-1] = np.nan
    with pytest.raises(ValueError, match="no freeze-time quinella odds"):
        loaded.require_inputs(inputs, replace(quotes, odds=tuple(odds)))
    with pytest.raises(ValueError, match="races of the stage inputs"):
        loaded.require_inputs(inputs, type(quotes)(quotes.race_ids[1:], quotes.odds[1:]))
    names = (*inputs.feature_names[1:], inputs.feature_names[0])
    with pytest.raises(ValueError, match="columns of the training"):
        loaded.require_inputs(replace(inputs, feature_names=names), quotes)


def _edited(change: Callable[[dict[str, Any]], None]) -> Callable[[Path], None]:
    def edit(copy: Path) -> None:
        manifest = _manifest((copy, ""))
        change(manifest)
        (copy / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    return edit


def test_a_changed_artifact_is_rejected(artifact: Pinned, tmp_path: Path) -> None:
    def longer(copy: Path) -> None:
        text = (copy / "third.txt").read_text(encoding="utf-8")
        (copy / "third.txt").write_text(text + "\n", encoding="utf-8")

    def extended(copy: Path) -> None:
        (copy / "extra.txt").write_text("x", encoding="utf-8")

    cases: list[tuple[Callable[[Path], None], str]] = [
        (longer, "third.txt differs"),
        (extended, "exactly the files"),
        (lambda copy: (copy / "wide.txt").unlink(), "exactly the files"),
        (_edited(lambda m: m.update(format_version=2)), "unsupported stage model format"),
        (_edited(lambda m: m.update(lightgbm_version="0")), "trained with LightGBM 0"),
        (_edited(lambda m: m.update(purchase_year=2016)), "another purchase year"),
        (_edited(lambda m: m.pop("seed")), "manifest has missing"),
        (_edited(lambda m: m["boosters"]["winner"].update(iterations=1000)), "its manifest"),
        (
            _edited(lambda m: m["inputs"]["rule_values"].update(manifest_sha256="0" * 64)),
            "differ from the ones the inputs pin",
        ),
        (
            _edited(lambda m: m.update(label_usable_through="2015-01-05T00:00:00+00:00")),
            "not usable at the first freeze",
        ),
    ]
    for number, (change, message) in enumerate(cases):
        copy = tmp_path / str(number)
        shutil.copytree(artifact[0], copy)
        change(copy)
        digest = hashlib.sha256((copy / "manifest.json").read_bytes()).hexdigest()
        with pytest.raises(ValueError, match=message):
            _read((copy, digest))
    with pytest.raises(ValueError, match="pinned SHA-256"):
        _read((artifact[0], "0" * 64))


def test_training_notices_values_that_change_while_it_runs(
    datamart: Pinned, seeds: dict[int, Seeded], tmp_path: Path
) -> None:
    values = tmp_path / "values"
    shutil.copytree(seeds[3].values[0], values)
    pinned = replace(seeds[3], values=(values, seeds[3].values[1]))

    def replaced(*arguments: Any, **options: Any) -> Any:
        models = fit_final_models(*arguments, **options)
        manifest = _manifest(pinned.values)
        manifest["sided_rule"]["scale_yen"] += 1
        (values / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return models

    with patch("models.experiments.stage_final_fit.fit_final_models", side_effect=replaced):
        code, text = _train(tmp_path / "out", datamart, pinned)
    assert (code, "differ from the ones the inputs pin" in text) == (1, True), text
    assert not (tmp_path / "out").exists()


def test_training_rejects_values_from_other_inputs(
    datamart: Pinned, seeds: dict[int, Seeded], tmp_path: Path
) -> None:
    mixed = replace(seeds[3], values=seeds[4].values)
    code, text = _train(tmp_path / "out", datamart, mixed)
    assert (code, "fitted on other inputs" in text) == (1, True), text
    code, text = _train(tmp_path / "out", datamart, seeds[3], "purchase_year=2016")
    assert (code, "another purchase year" in text) == (1, True), text


@pytest.mark.parametrize(("error", "code"), [(RuntimeError("disk"), 1), (KeyboardInterrupt(), 130)])
def test_a_failure_publishes_nothing(
    datamart: Pinned,
    seeds: dict[int, Seeded],
    tmp_path: Path,
    error: BaseException,
    code: int,
) -> None:
    def fit(output: Path) -> int:
        options = [*seeds[3].pins(datamart), *FIT]
        return _run("fit-betting-rule", output, "betting_rule", "fit", *options)[0]

    def check(output: Path) -> int:
        return _check(output, *_check_options(seeds))[0]

    def train(output: Path) -> int:
        return _train(output, datamart, seeds[3])[0]

    existing, output = tmp_path / "existing", tmp_path / "out"
    existing.mkdir()
    for place, command in (
        ("models.experiments.betting_rule_fit.fit_rule_values", fit),
        ("models.experiments.betting_rule_evaluation.check_purchase_year", check),
        ("models.experiments.stage_final_fit.fit_final_models", train),
    ):
        with patch(place, side_effect=error):
            assert command(output) == code, place
        assert command(existing) == 1
    # Writing starts inside the staging directory, which must not survive either.
    for writing, command in (
        ("data.saver.write_json.write_json", fit),
        ("data.saver.write_json.write_json", check),
        ("models.artifacts.stage_model.read_stage_model", train),
    ):
        with patch(writing, side_effect=error):
            assert command(output) == code, writing
    assert [item.name for item in tmp_path.iterdir()] == ["existing"]
    assert list(existing.iterdir()) == []


_DIGEST = f"'{'a' * 64}'"


def _placeholder(*names: str) -> list[str]:
    return [
        part for name in names for part in (f"{name}_path=a", f"{name}_manifest_sha256={_DIGEST}")
    ]


def test_the_shipped_settings_are_those_fixed_before_the_results() -> None:
    # ADR-061 drew the seeds once; ADR-068 records the rest. Change them with an ADR only.
    seeds = [
        17908901,
        373582925,
        567569706,
        932584940,
        1704657298,
        1862293544,
        1905057832,
        1958142783,
        2020295918,
        2049668095,
    ]
    runs = ",".join(f"{{values_path:v,values_manifest_sha256:{_DIGEST}}}" for _ in seeds)
    check = load_rule_check_config(CONFIGS / "betting_rule", overrides=[f"runs=[{runs}]"])
    assert check["seeds"] == seeds
    assert (check["purchase_year"], check["minimum_recovery"]) == (2026, 1.0)
    assert check["minimum_passing_seeds"] == 8
    pins = _placeholder("datamart", "stage_predictions", "combination_odds")
    fit = load_rule_fit_config(CONFIGS / "betting_rule", overrides=[*pins, "purchase_year=2026"])
    assert (fit["first_fit_year"], fit["scale_years"], fit["first_freeze_at"]) == (2015, 5, None)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ("+extra=1", "missing or unsupported keys"),
        ("purchase_year=26", "four-digit years"),
        ("scale_years=0", "scale_years must be a positive integer"),
        ("first_freeze_at=soon", "ISO 8601"),
        ("first_freeze_at='2027-01-04T09:45:00'", "ISO 8601 time with an offset"),
        ("datamart_manifest_sha256=abc", "lowercase SHA-256"),
    ],
)
def test_malformed_fit_settings_are_rejected(override: str, message: str) -> None:
    pins = _placeholder("datamart", "stage_predictions", "combination_odds")
    with pytest.raises(ValueError, match=message):
        load_rule_fit_config(
            CONFIGS / "betting_rule", overrides=[*pins, "purchase_year=2026", override]
        )


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ("seeds=[]", "nonempty list"),
        ("seeds=[1,1]", "must be different"),
        ("seeds=[1,2,3]", "one entry per seed"),
        ("runs=[{values_path:v},{values_path:v}]", "every run must name"),
        ("minimum_recovery=0", "must be positive"),
        ("minimum_passing_seeds=3", "between one and the number of seeds"),
        ("bootstrap.confidence=1", "between zero and one"),
        ("~bootstrap", "missing or unsupported keys"),
    ],
)
def test_malformed_check_settings_are_rejected(override: str, message: str) -> None:
    run = f"{{values_path:v,values_manifest_sha256:{_DIGEST}}}"
    base = ["seeds=[1,2]", f"runs=[{run},{run}]", "minimum_passing_seeds=2"]
    with pytest.raises(ValueError, match=message):
        load_rule_check_config(CONFIGS / "betting_rule", overrides=[*base, override])


def test_final_training_settings_name_every_input() -> None:
    names = ("datamart", "stage_predictions", "combination_odds", "rule_values")
    base = [*_placeholder(*names), "purchase_year=2027"]
    config = load_final_training_config(CONFIGS / "stage_models", overrides=base)
    assert config["purchase_year"] == 2027
    with pytest.raises(ValueError, match="rule_values_path"):
        load_final_training_config(
            CONFIGS / "stage_models", overrides=[*base, "rule_values_path=''"]
        )


def test_importing_the_commands_stays_light() -> None:
    script = (
        "import sys; import cli.betting_rule, cli.stage_artifact; "
        "print(sorted({'numpy', 'pyarrow', 'lightgbm', 'hydra', 'models', 'make_datamart'} "
        "& set(sys.modules)))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "[]"
