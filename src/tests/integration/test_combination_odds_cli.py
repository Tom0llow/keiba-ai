"""Tests for predicting and scoring the combination odds through the command line."""

import json
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from typer.testing import CliRunner

from configuration.combination_odds import (
    load_combination_evaluation_config,
    load_combination_prediction_config,
)
from data.loader.file_hash import file_sha256
from main import app
from models.dataset.stage_arrays import PlaceOutputs, WinnerOutputs
from models.serialization import stage_predictions
from tests.combination_fixtures import exponents_of, synthetic_predictions, with_older_quotes
from tests.stage_fixtures import ALL_FEATURES, StageWorld, stage_world, write_datamart

pytestmark = pytest.mark.integration
runner = CliRunner()
CONFIGS = Path(__file__).resolve().parents[3] / "configs" / "combination_odds"
FIRST_PLACED = 2014
SMALL = [
    *(
        f"{pool}.{name}"
        for pool in ("quinella", "wide", "trio")
        for name in (
            "lightgbm.min_data_in_leaf=20",
            "lightgbm.num_leaves=7",
            "lightgbm.num_threads=1",
            "num_boost_round=10",
            "early_stopping_rounds=5",
        )
    ),
    "trio.max_rows_per_year=1200",
    "last_year=2016",
]
type Pinned = tuple[Path, str]


def _invoke(command: str, output: Path, overrides: list[str], config: str) -> tuple[int, str]:
    options = [part for item in overrides for part in ("--override", item)]
    result = runner.invoke(
        app,
        [
            *("model", command, "--output", str(output), "--config-dir", str(CONFIGS)),
            *("--config-name", config, *options),
        ],
    )
    return result.exit_code, result.stdout + result.stderr


def _pin(name: str, pinned: Pinned) -> list[str]:
    path, digest = pinned
    return [f"{name}_path={path.as_posix()}", f"{name}_manifest_sha256='{digest}'"]


def _stage_table(world: StageWorld) -> pa.Table:
    """Return the untrained predictions of every year of a world."""
    predictions = synthetic_predictions(world, FIRST_PLACED)
    offsets = world.inputs.offsets
    tables = []
    for year in sorted(set(world.inputs.years.tolist())):
        races = np.flatnonzero(world.inputs.years == year)
        rows = slice(int(offsets[races[0]]), int(offsets[races[-1] + 1]))
        winner = WinnerOutputs(
            predictions.log_market_share[rows],
            predictions.log_win[rows],
            predictions.final_win_odds[rows],
        )
        second = tuple(
            scores for race in races if (scores := predictions.second_scores[race]) is not None
        )
        places = PlaceOutputs(predictions.win[rows], predictions.third_scores[rows], second)
        tables.append(
            stage_predictions.prediction_table(
                world.inputs, races, winner, places if year >= FIRST_PLACED else None
            )
        )
    return pa.concat_tables(tables).combine_chunks()


def _write_stage_predictions(
    path: Path, world: StageWorld, delayed: StageWorld, datamarts: dict[str, Pinned]
) -> Pinned:
    """Publish untrained predictions in the real format of ``predict-stages-yearly``."""
    path.mkdir(parents=True)
    files = {}
    for name, side in (("predictions.parquet", world), ("delayed_predictions.parquet", delayed)):
        table = _stage_table(side)
        pq.write_table(table, path / name)
        files[name] = {"sha256": file_sha256(path / name), "rows": table.num_rows}
    identities: dict[str, dict[str, object]] = {
        name: {
            "manifest_sha256": digest,
            "snapshot_id": "one",
            "rules_sha256": "r",
            "fitted_sha256": {},
            "held_races": 0,
            "quote_cutoff_minutes": 5 if name == "datamart" else 10,
        }
        for name, (_, digest) in datamarts.items()
    }
    stages = {
        "win_blend": [1.0, 0.0, 0.0],
        "second_exponent": 0.8,
        "third_exponent": 0.7,
        "second_iterations": 1,
        "third_iterations": 1,
        "train_races": 1,
        "early_stopping_races": 1,
        "races_with_late_labels": 0,
        "last_label_usable_after": "2013-01-01T00:00:00+00:00",
    }
    folds = [
        {
            "purchase_year": year,
            "predicted_races": 1,
            "first_freeze_at": "",
            "winner": {},
            "final_win_odds": {},
            "stages": {
                **stages,
                "market_second_exponent": exponents_of(year)[0],
                "market_third_exponent": exponents_of(year)[1],
            }
            if year >= FIRST_PLACED
            else None,
        }
        for year in sorted(set(world.inputs.years.tolist()))
    ]
    manifest = stage_predictions.build_manifest(
        inputs=identities,
        config={},
        folds=folds,
        files=files,
        provenance={"source_sha256": "stage-source"},
    )
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return path, file_sha256(path / "manifest.json")


@pytest.fixture(scope="module")
def world() -> StageWorld:
    return stage_world(
        range(2012, 2017), races_per_year=24, sizes=(8, 9, 6), feature_names=ALL_FEATURES
    )


@pytest.fixture(scope="module")
def inputs(world: StageWorld, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Pinned]:
    """Publish both datamarts and their stage predictions; results of 2016 cannot be read."""
    root = tmp_path_factory.mktemp("inputs")
    late = with_older_quotes(world)
    pins = {
        "datamart": write_datamart(root / "asof", world),
        "delayed_datamart": write_datamart(root / "late", late, quote_cutoff_minutes=10),
    }
    for path, _ in pins.values():
        for name in ("labels", "combinations"):
            (path / "year=2016" / f"{name}.parquet").write_bytes(b"closed")
    pins["stage_predictions"] = _write_stage_predictions(root / "stages", world, late, pins)
    return pins


def _predict(output: Path, pins: dict[str, Pinned], *overrides: str) -> tuple[int, str]:
    pinned = [part for name, value in pins.items() for part in _pin(name, value)]
    return _invoke(
        "predict-combination-odds-yearly", output, [*pinned, *SMALL, *overrides], "predict"
    )


@pytest.fixture(scope="module")
def predictions(inputs: dict[str, Pinned], tmp_path_factory: pytest.TempPathFactory) -> Pinned:
    output = tmp_path_factory.mktemp("odds") / "yearly"
    code, text = _predict(output, inputs)
    assert code == 0, text
    digest = file_sha256(output / "manifest.json")
    assert f"manifest_sha256={digest}" in text
    return output, digest


def _evaluate(
    output: Path, pins: dict[str, Pinned], *overrides: str, config: str = "develop"
) -> tuple[int, str]:
    pinned = [part for name, value in pins.items() for part in _pin(name, value)]
    if "delayed_datamart" not in pins:
        pinned += ["delayed_datamart_path=null", "delayed_datamart_manifest_sha256=null"]
    return _invoke(
        "evaluate-combination-odds",
        output,
        [*pinned, "bootstrap.resamples=20", *overrides],
        config,
    )


def test_predictions_name_their_inputs_and_print_no_result(
    inputs: dict[str, Pinned], predictions: Pinned, tmp_path: Path
) -> None:
    path, _ = predictions
    assert sorted(item.name for item in path.iterdir()) == [
        "delayed_predictions.parquet",
        "manifest.json",
        "predictions.parquet",
    ]
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    recorded = manifest["inputs"]
    assert recorded["stage_predictions"] == {
        "manifest_sha256": inputs["stage_predictions"][1],
        "source_sha256": "stage-source",
    }
    assert recorded["datamart"]["manifest_sha256"] == inputs["datamart"][1]
    assert recorded["delayed_datamart"]["quote_cutoff_minutes"] == 10
    assert [fold["purchase_year"] for fold in manifest["folds"]] == [2014, 2015, 2016]
    assert manifest["config"]["trio"]["max_rows_per_year"] == 1200

    normal_only = {name: pin for name, pin in inputs.items() if name != "delayed_datamart"}
    code, text = _predict(tmp_path / "again", normal_only)
    assert code == 0, text
    again = tmp_path / "again"
    assert sorted(item.name for item in again.iterdir()) == ["manifest.json", "predictions.parquet"]
    assert file_sha256(again / "predictions.parquet") == file_sha256(path / "predictions.parquet")
    # A payout ratio is the score of the year before, so not one more field may be printed.
    year = (
        "phase=year year=<n> quinella_iterations=<n> wide_iterations=<n> trio_iterations=<n> "
        "year_seconds=<n> seconds=<n>"
    )
    assert _shape(text) == [
        "Predicted combination odds: years=<n> races=<n> manifest_sha256=<digest>",
        "phase=publish seconds=<n>",
        "phase=read races=<n> seconds=<n>",
        *([year] * 3),
    ]
    assert "races=48 " in text


def _shape(text: str) -> list[str]:
    """Return every printed line, sorted, with its numbers and digests masked."""
    masked = re.sub(r"\b[0-9a-f]{64}\b", "<digest>", text)
    return sorted(re.sub(r"=[0-9.]+(?= |$)", "=<n>", line) for line in masked.splitlines())


def test_scoring_opens_the_results_of_the_scored_years_only(
    inputs: dict[str, Pinned], predictions: Pinned, tmp_path: Path
) -> None:
    pins = {**inputs, "predictions": predictions}
    output = tmp_path / "report"
    # The results of 2016 are broken, and 2012 and 2013 are not scored either.
    copy = _broken_results(inputs["datamart"], tmp_path / "copy", [2012, 2013])
    code, text = _evaluate(output, {**pins, "datamart": copy}, "score_years=[2014,2015]")
    assert code == 0, text
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert f"report_sha256={file_sha256(output / 'report.json')}" in text
    assert report["format"] == "combination_odds_evaluation"
    made = json.loads((predictions[0] / "manifest.json").read_text(encoding="utf-8"))
    assert report["inputs"] == {
        "predictions_manifest_sha256": predictions[1],
        "predictions_source_sha256": made["provenance"]["source_sha256"],
        **made["inputs"],
    }
    assert report["config"]["score_years"] == [2014, 2015]
    assert report["config"]["odds_bands"] == [5, 10, 20, 50, 100, 300, 1000]
    assert len(report["provenance"]["source_sha256"]) == 64
    assert len(report["limitations"]) == 4
    assert any("not a return" in text for text in report["limitations"])
    assert [row["year"] for row in report["odds_errors"]["trio"]["by_year"]] == [2014, 2015]
    assert [row["year"] for row in report["joint_probability"]["by_year"]] == [2015]
    delayed = report["delayed_quotes"]
    assert delayed["normal"] != delayed["delayed"]
    scored = sum(row["predicted"] for row in report["races"])
    assert delayed["races"] == scored
    assert _shape(text) == [
        "Evaluated combination odds: years=<n> races=<n> report_sha256=<digest>",
        "phase=publish seconds=<n>",
        "phase=read races=<n> seconds=<n>",
    ]
    assert f"years=2 races={scored} " in text

    code, text = _evaluate(tmp_path / "closed", pins, "score_years=[2016]")
    assert (code, "differ from the manifest" in text) == (1, True), text


def _broken_results(pinned: Pinned, copy: Path, years: list[int]) -> Pinned:
    """Copy a datamart and break the result files of some years."""
    for source in sorted(pinned[0].rglob("*")):
        if source.is_file():
            target = copy / source.relative_to(pinned[0])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
    for year in years:
        for name in ("labels", "combinations"):
            (copy / f"year={year}" / f"{name}.parquet").write_bytes(b"closed")
    return copy, pinned[1]


def test_the_older_version_is_optional_when_scoring(
    inputs: dict[str, Pinned], predictions: Pinned, tmp_path: Path
) -> None:
    pins = {**inputs, "predictions": predictions}
    del pins["delayed_datamart"]
    code, text = _evaluate(tmp_path / "report", pins, "score_years=[2015]")
    assert code == 0, text
    report = json.loads((tmp_path / "report" / "report.json").read_text(encoding="utf-8"))
    assert report["delayed_quotes"] is None
    assert report["inputs"]["delayed_datamart"] is None
    # Leaving it out must be a decision: the shipped profiles do not run without the keys.
    pinned = [part for name, value in pins.items() for part in _pin(name, value)]
    for profile in ("develop", "confirm"):
        code, text = _invoke(
            "evaluate-combination-odds",
            tmp_path / profile,
            [*pinned, "score_years=[2015]"],
            profile,
        )
        assert (code, "delayed_datamart_path" in text) == (1, True), text


def test_a_changed_file_with_the_same_number_of_rows_is_rejected(
    inputs: dict[str, Pinned], predictions: Pinned, tmp_path: Path
) -> None:
    path, digest = predictions
    copy = tmp_path / "copy"
    copy.mkdir()
    for source in path.iterdir():
        (copy / source.name).write_bytes(source.read_bytes())
    rows = pq.read_table(copy / "predictions.parquet")
    values = rows["trio_odds"].to_pylist()
    values[0][0] *= 2
    index = rows.schema.get_field_index("trio_odds")
    field = rows.schema.field(index)
    changed = rows.set_column(index, field, pa.array(values, field.type))
    pq.write_table(changed, copy / "predictions.parquet")
    code, text = _evaluate(
        tmp_path / "report", {**inputs, "predictions": (copy, digest)}, "score_years=[2015]"
    )
    assert (code, "differs from its manifest" in text) == (1, True), text


def test_other_inputs_are_rejected(
    world: StageWorld, inputs: dict[str, Pinned], predictions: Pinned, tmp_path: Path
) -> None:
    output = tmp_path / "output"
    other = write_datamart(tmp_path / "other", world, snapshot_id="two")
    scoring = {**inputs, "predictions": predictions}
    stages, digest = inputs["stage_predictions"]
    manifest = json.loads((stages / "manifest.json").read_text(encoding="utf-8"))
    alone = tmp_path / "alone"
    alone.mkdir()
    (alone / "predictions.parquet").write_bytes((stages / "predictions.parquet").read_bytes())
    del manifest["files"]["delayed_predictions.parquet"]
    manifest["inputs"]["delayed_datamart"] = None
    (alone / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    without_late = (alone, file_sha256(alone / "manifest.json"))
    score = "score_years=[2015]"
    normal_only = (tmp_path / "normal", "")
    code, text = _predict(
        normal_only[0], {name: pin for name, pin in inputs.items() if name != "delayed_datamart"}
    )
    assert code == 0, text
    normal_only = (normal_only[0], file_sha256(normal_only[0] / "manifest.json"))
    cases = [
        (_predict(output, {**inputs, "datamart": other}), "made from another datamart"),
        (_predict(output, {**inputs, "delayed_datamart": other}), "another delayed_datamart"),
        (
            _predict(output, {**inputs, "stage_predictions": without_late}),
            "have no older-quote version",
        ),
        (_predict(output, {**inputs, "stage_predictions": (stages, "0" * 64)}), "pinned SHA-256"),
        (_predict(output, inputs, "last_year=2017"), "do not cover 2012 to 2017"),
        (_predict(output, inputs, "last_year=2013"), "last_year must be 2014, the first with"),
        (_predict(output, inputs, "+trio.lightgbm.objective=l1"), "must name exactly"),
        (_evaluate(output, {**scoring, "datamart": other}, score), "made from another datamart"),
        (
            _evaluate(output, {**scoring, "stage_predictions": without_late}, score),
            "made from other stage predictions",
        ),
        (_evaluate(output, scoring, "score_years=[2017]"), "do not cover every scored year"),
        (
            _evaluate(output, {**scoring, "predictions": normal_only}, score),
            "the combination odds have no older-quote version",
        ),
        (_evaluate(output, {**scoring, "predictions": (stages, digest)}, score), "unsupported"),
    ]
    for (code, text), message in cases:
        assert (code, message in text) == (1, True), text
    assert not output.exists()


def test_each_command_hands_every_version_its_own_inputs(
    world: StageWorld, inputs: dict[str, Pinned], predictions: Pinned, tmp_path: Path
) -> None:
    walk = "models.experiments.combination_odds_walk_forward.predict_combination_odds_yearly"
    score = "models.experiments.combination_odds_evaluation.evaluate_combination_odds"
    with patch(walk, side_effect=RuntimeError("stop")) as seen:
        _predict(tmp_path / "odds", inputs)
    normal, late = seen.call_args.args[0], seen.call_args.kwargs["delayed"]
    with patch(score, side_effect=RuntimeError("stop")) as seen:
        pins = {**inputs, "predictions": predictions}
        _evaluate(tmp_path / "report", pins, "score_years=[2014,2015]")
    scored, scored_late = seen.call_args.args[0], seen.call_args.kwargs["delayed"]

    older = with_older_quotes(world)
    for source, side in (
        (world, normal),
        (older, late),
        (world, scored.inputs),
        (older, scored_late.inputs),
    ):
        expected = synthetic_predictions(source, FIRST_PLACED)
        first = expected.race_ids.index(side.predictions.race_ids[0])
        rows = slice(int(expected.offsets[first]), None)
        count = len(side.predictions.log_win)
        np.testing.assert_array_equal(side.predictions.log_win, expected.log_win[rows][:count])
        years = sorted(set(side.stage.years.tolist()))
        assert [side.market_exponents[year] for year in years] == [
            exponents_of(max(year, FIRST_PLACED)) for year in years
        ]
    assert not np.array_equal(normal.quinella.odds[-1], late.quinella.odds[-1])
    for source, side, file in (
        (world, scored, "predictions.parquet"),
        (older, scored_late, "delayed_predictions.parquet"),
    ):
        first = world.inputs.race_ids.index(side.inputs.stage.race_ids[0])
        quoted = source.inputs.column("m5_o")[world.inputs.offsets[first] :]
        actual = side.inputs.stage.column("m5_o")
        np.testing.assert_array_equal(actual, quoted[: len(actual)])
        table = pq.read_table(predictions[0] / file)
        assert side.predictions.odds["trio"][0].tolist() == table["trio_odds"][0].as_py()


@pytest.mark.parametrize(("error", "code"), [(RuntimeError("disk"), 1), (KeyboardInterrupt(), 130)])
def test_a_failure_publishes_nothing(
    inputs: dict[str, Pinned],
    predictions: Pinned,
    tmp_path: Path,
    error: BaseException,
    code: int,
) -> None:
    walk = "models.experiments.combination_odds_walk_forward.predict_combination_odds_yearly"
    score = "models.experiments.combination_odds_evaluation.evaluate_combination_odds"
    pins = {**inputs, "predictions": predictions}
    # The second place fails in the middle of writing, after the first table is on disk.
    writing = "data.saver.write_json.write_json"
    for place in (walk, writing):
        with patch(place, side_effect=error):
            assert _predict(tmp_path / "odds", inputs)[0] == code
    for place in (score, writing):
        with patch(place, side_effect=error):
            assert _evaluate(tmp_path / "report", pins, "score_years=[2015]")[0] == code
    assert list(tmp_path.iterdir()) == []
    existing = tmp_path / "existing"
    existing.mkdir()
    assert _predict(existing, inputs)[0] == 1
    assert _evaluate(existing, {**inputs, "predictions": predictions})[0] == 1
    assert list(existing.iterdir()) == []


_DIGEST = f"'{'a' * 64}'"
_INPUT_PINS = [
    "stage_predictions_path=a",
    f"stage_predictions_manifest_sha256={_DIGEST}",
    "datamart_path=b",
    f"datamart_manifest_sha256={_DIGEST}",
]
_LATE_PINS = ["delayed_datamart_path=d", f"delayed_datamart_manifest_sha256={_DIGEST}"]
_SCORE_PINS = [
    *_INPUT_PINS,
    *_LATE_PINS,
    "predictions_path=c",
    f"predictions_manifest_sha256={_DIGEST}",
]


def test_the_shipped_profiles_split_development_from_the_single_scoring() -> None:
    develop, confirm = (
        load_combination_evaluation_config(CONFIGS, config_name=name, overrides=_SCORE_PINS)
        for name in ("develop", "confirm")
    )
    assert develop["score_years"] == list(range(2014, 2021))
    assert confirm == {**develop, "score_years": list(range(2021, 2026))}
    predict = load_combination_prediction_config(CONFIGS, overrides=_INPUT_PINS)
    pools = [predict[pool] for pool in ("quinella", "wide", "trio")]
    assert all(isinstance(pool, dict) for pool in pools)
    # The model definition is fixed until the 2026 check (ADR-064): change it with its ADR.
    limits = [pool.pop("max_rows_per_year") for pool in pools]  # type: ignore[attr-defined]
    assert limits == [None, None, 900_000]
    trees = {
        "learning_rate": 0.06,
        "num_leaves": 63,
        "min_data_in_leaf": 1000,
        "feature_fraction": 0.6,
        "bagging_fraction": 0.7,
        "bagging_freq": 1,
        "num_threads": 8,
        "seed": 0,
        "deterministic": True,
        "force_col_wise": True,
    }
    definition = {"lightgbm": trees, "num_boost_round": 900, "early_stopping_rounds": 40}
    assert pools == [definition] * 3
    windows = ("training_years", "payout_ratio_bands", "trio_blend_years", "last_year")
    assert [predict[name] for name in windows] == [4, 6, 3, 2025]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ("+extra=1", "missing or unsupported keys"),
        ("~wide", "missing or unsupported keys"),
        ("stage_predictions_path=''", "stage_predictions_path must be a nonempty string"),
        ("datamart_manifest_sha256=abc", "lowercase SHA-256"),
        ("delayed_datamart_path=c", "delayed_datamart_manifest_sha256 must be"),
        ("last_year=25", "four-digit years"),
        ("training_years=0", "training_years must be a positive integer"),
        ("trio_blend_years=two", "must be an integer"),
        ("~trio.max_rows_per_year", "trio must contain"),
        ("trio.max_rows_per_year=0", "must be a positive integer"),
        ("wide.num_boost_round=0", "must be a positive integer"),
        ("~quinella.lightgbm.seed", "quinella.lightgbm must name exactly"),
    ],
)
def test_malformed_prediction_settings_are_rejected(override: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_combination_prediction_config(CONFIGS, overrides=[*_INPUT_PINS, override])


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ("+extra=1", "missing or unsupported keys"),
        ("predictions_manifest_sha256=abc", "lowercase SHA-256"),
        ("score_years=[2014,2016]", "must be consecutive"),
        ("bootstrap.resamples=0", "positive integer"),
        ("odds_bands=[]", "positive limits"),
        ("odds_bands=[0,5]", "positive limits"),
        ("odds_bands=[5,5]", "strictly increasing"),
        ("win_probability_bands=[0.1,1.0]", "start at zero and end at one"),
    ],
)
def test_malformed_evaluation_settings_are_rejected(override: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_combination_evaluation_config(CONFIGS, overrides=[*_SCORE_PINS, override])


def test_importing_the_commands_stays_light() -> None:
    script = (
        "import sys; import cli.combination_odds; "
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
