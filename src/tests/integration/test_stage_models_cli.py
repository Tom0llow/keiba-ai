"""Tests for predicting and scoring the stage models through the command line."""

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pyarrow.parquet as pq
import pytest
from typer.testing import CliRunner

from configuration.stage_models import (
    load_stage_evaluation_config,
    load_stage_prediction_config,
)
from data.loader.file_hash import file_sha256
from main import app
from models.backends.lightgbm_stages import TreeSettings
from models.experiments.stage_models import StageTreeSettings
from models.experiments.stage_walk_forward import WalkForwardSettings, predict_yearly
from tests.stage_fixtures import ALL_FEATURES, StageWorld, stage_world, write_datamart

pytestmark = pytest.mark.integration
runner = CliRunner()
CONFIGS = Path(__file__).resolve().parents[3] / "configs" / "stage_models"
TREE_OVERRIDES = [
    f"{tree}.{name}"
    for tree in ("winner", "final_win_odds", "second", "third")
    for name in (
        "lightgbm.min_data_in_leaf=20",
        "lightgbm.num_threads=1",
        "num_boost_round=15",
        "early_stopping_rounds=5",
    )
]
YEARS = [
    "winner_train_start_year=2010",
    "winner_first_year=2012",
    "stage_first_year=2014",
    "last_year=2015",
]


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


def _pin(name: str, path: Path, digest: str) -> list[str]:
    return [f"{name}_path={path.as_posix()}", f"{name}_manifest_sha256='{digest}'"]


def _predict(output: Path, datamart: tuple[Path, str], *overrides: str) -> tuple[int, str]:
    return _invoke(
        "predict-stages-yearly",
        output,
        [*_pin("datamart", *datamart), *YEARS, *TREE_OVERRIDES, *overrides],
        "predict",
    )


def _evaluate(
    output: Path,
    predictions: tuple[Path, str],
    datamart: tuple[Path, str],
    *overrides: str,
    config: str = "develop",
) -> tuple[int, str]:
    return _invoke(
        "evaluate-stages",
        output,
        [
            *_pin("predictions", *predictions),
            *_pin("datamart", *datamart),
            "bootstrap.resamples=20",
            *overrides,
        ],
        config,
    )


@pytest.fixture(scope="module")
def world() -> StageWorld:
    return stage_world(range(2010, 2016), races_per_year=40, feature_names=ALL_FEATURES)


@pytest.fixture(scope="module")
def datamart(world: StageWorld, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """Publish a datamart whose last label file cannot be read."""
    path, digest = write_datamart(tmp_path_factory.mktemp("datamart") / "asof", world)
    (path / "year=2015" / "labels.parquet").write_bytes(b"closed")
    return path, digest


@pytest.fixture(scope="module")
def delayed(world: StageWorld, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    features = world.inputs.features.copy()
    features[:, ALL_FEATURES.index("m5_lead")] = 10
    older = replace(world, inputs=replace(world.inputs, features=features))
    return write_datamart(
        tmp_path_factory.mktemp("delayed") / "asof", older, quote_cutoff_minutes=10
    )


@pytest.fixture(scope="module")
def predictions(
    datamart: tuple[Path, str], delayed: tuple[Path, str], tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, str]:
    output = tmp_path_factory.mktemp("predictions") / "yearly"
    # The results of the last purchase year are not needed: their file is broken.
    code, text = _predict(output, datamart, *_pin("delayed_datamart", *delayed))
    assert code == 0, text
    digest = file_sha256(output / "manifest.json")
    assert f"manifest_sha256={digest}" in text
    assert "loss" not in text
    assert "phase=year year=2012" in text
    return output, digest


def test_predictions_are_published_with_their_inputs_and_no_result(
    world: StageWorld, predictions: tuple[Path, str], datamart: tuple[Path, str]
) -> None:
    path, _ = predictions
    assert sorted(item.name for item in path.iterdir()) == [
        "delayed_predictions.parquet",
        "manifest.json",
        "predictions.parquet",
    ]
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["inputs"]["datamart"]["manifest_sha256"] == datamart[1]
    assert manifest["inputs"]["delayed_datamart"]["quote_cutoff_minutes"] == 10
    assert manifest["config"]["winner"]["num_boost_round"] == 15
    text = json.dumps({key: manifest[key] for key in ("inputs", "folds", "files")})
    assert not {word for word in ("loss", "nll", "score", "finish") if word in text}

    assert manifest["inputs"]["datamart"]["snapshot_id"] == "one"

    # The datamart is ordered by freeze, the predictions and their training by race.
    stored = pq.read_table(datamart[0] / "year=2014" / "races.parquet")["race_id"].to_pylist()
    assert stored != sorted(stored)
    trees = [
        TreeSettings(tree["lightgbm"], tree["num_boost_round"], tree["early_stopping_rounds"])
        for tree in (
            manifest["config"][name] for name in ("winner", "final_win_odds", "second", "third")
        )
    ]
    settings = WalkForwardSettings(2010, 2012, 2014, 2015, StageTreeSettings(*trees))
    expected = predict_yearly(world.inputs, world.labels(2015), settings).predictions
    assert pq.read_table(path / "predictions.parquet").equals(expected)


def test_scoring_opens_the_results_of_the_scored_years_only(
    tmp_path: Path,
    world: StageWorld,
    predictions: tuple[Path, str],
    datamart: tuple[Path, str],
) -> None:
    # The label file of 2015 is broken, and so is that of 2012 here.
    copy = tmp_path / "copy"
    for source in datamart[0].rglob("*"):
        if source.is_file():
            target = copy / source.relative_to(datamart[0])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
    (copy / "year=2012" / "labels.parquet").write_bytes(b"closed")
    output = tmp_path / "scores"
    code, text = _evaluate(output, predictions, (copy, datamart[1]), "score_years=[2013,2014]")
    assert code == 0, text
    assert "loss" not in text

    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert f"report_sha256={file_sha256(output / 'report.json')}" in text
    assert (report["format"], report["format_version"]) == ("stage_probability_evaluation", 1)
    assert report["score_years"] == [2013, 2014]
    assert [row["year"] for row in report["races"]] == [2013, 2014]
    assert [row["year"] for row in report["winner"]["by_year"]] == [2013, 2014]
    assert report["eight_or_more_runners"]["races"] == 40
    assert report["delayed_quotes"]["races"] == 40
    assert report["inputs"]["predictions_manifest_sha256"] == predictions[1]
    assert report["inputs"]["delayed_datamart"]["quote_cutoff_minutes"] == 10
    assert len(report["limitations"]) == 4
    won = (
        world.finish[np.repeat(np.isin(world.inputs.years, [2013, 2014]), world.inputs.sizes)] == 1
    )
    table = pq.read_table(predictions[0] / "predictions.parquet").to_pydict()
    kept = [
        value
        for value, year in zip(table["log_win"], table["test_year"], strict=True)
        if year in (2013, 2014)
    ]
    assert report["winner"]["pooled"]["winner_model"] == pytest.approx(-np.array(kept)[won].mean())

    code, text = _evaluate(tmp_path / "closed", predictions, datamart, "score_years=[2014,2015]")
    assert (code, "labels differ from the manifest" in text) == (1, True)
    assert not (tmp_path / "closed").exists()


def test_the_shipped_profiles_split_development_from_the_single_scoring() -> None:
    pins = [f"{name}_manifest_sha256='{'0' * 64}'" for name in ("predictions", "datamart")]
    pins += ["predictions_path=a", "datamart_path=b"]
    develop, confirm = (
        load_stage_evaluation_config(CONFIGS, config_name=name, overrides=pins)
        for name in ("develop", "confirm")
    )
    assert develop.pop("score_years") == list(range(2010, 2021))
    assert confirm.pop("score_years") == list(range(2021, 2026))
    assert develop == confirm
    predict = load_stage_prediction_config(CONFIGS, overrides=[pins[1], "datamart_path=b"])
    years = ("winner_train_start_year", "winner_first_year", "stage_first_year", "last_year")
    assert [predict[name] for name in years] == [2005, 2010, 2014, 2025]


_DIGEST = f"'{'0' * 64}'"
_PREDICT_PINS = ["datamart_path=a", f"datamart_manifest_sha256={_DIGEST}"]
_EVALUATE_PINS = [
    *_PREDICT_PINS,
    "predictions_path=b",
    f"predictions_manifest_sha256={_DIGEST}",
]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ("+extra=1", "missing or unsupported keys"),
        ("~third", "missing or unsupported keys"),
        ("datamart_path=''", "datamart_path must be a nonempty string"),
        ("datamart_manifest_sha256=abc", "lowercase SHA-256"),
        ("delayed_datamart_path=c", "delayed_datamart_manifest_sha256 must be"),
        (f"delayed_datamart_manifest_sha256={_DIGEST}", "delayed_datamart_path must be"),
        ("delayed_quote_cutoff_minutes=ten", "must be an integer"),
        ("last_year=25", "four-digit years"),
        ("~winner.early_stopping_rounds", "two boosting lengths"),
        ("second.num_boost_round=0", "must be a positive integer"),
        ("+winner.lightgbm.min_data_in_lef=5", "winner.lightgbm must name exactly"),
        ("~third.lightgbm.seed", "third.lightgbm must name exactly"),
        ("+final_win_odds.lightgbm.lambda_l2=1", "final_win_odds.lightgbm must name exactly"),
    ],
)
def test_malformed_prediction_settings_are_rejected(override: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_stage_prediction_config(CONFIGS, overrides=[*_PREDICT_PINS, override])


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ("+extra=1", "missing or unsupported keys"),
        ("predictions_manifest_sha256=abc", "lowercase SHA-256"),
        ("score_years=[]", "nonempty list"),
        ("score_years=[2014,2014]", "must be consecutive"),
        ("~bootstrap.seed", "resamples, seed and confidence"),
        ("bootstrap.resamples=0", "positive integer"),
        ("bootstrap.seed=-1", "non-negative integer"),
        ("bootstrap.confidence=1.0", "between zero and one"),
        ("win_probability_bands=[0.1,1.0]", "start at zero and end at one"),
        ("ticket_probability_bands=[0.0,0.5]", "start at zero and end at one"),
        ("win_probability_bands=[0.0,0.5,0.5,1.0]", "strictly increasing"),
    ],
)
def test_malformed_evaluation_settings_are_rejected(override: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_stage_evaluation_config(CONFIGS, overrides=[*_EVALUATE_PINS, override])


def test_the_delayed_cutoff_must_exceed_freeze(tmp_path: Path, datamart: tuple[Path, str]) -> None:
    pins = _pin("delayed_datamart", *datamart)
    code, text = _predict(tmp_path / "out", datamart, *pins, "delayed_quote_cutoff_minutes=5")
    assert (code, "must exceed the freeze offset" in text) == (1, True), text


def test_other_inputs_are_rejected(
    tmp_path: Path,
    world: StageWorld,
    predictions: tuple[Path, str],
    datamart: tuple[Path, str],
    delayed: tuple[Path, str],
) -> None:
    output = tmp_path / "output"
    other = write_datamart(tmp_path / "other", world, quote_cutoff_minutes=10, snapshot_id="two")
    cases = [
        (
            _predict(output, datamart, *_pin("delayed_datamart", *other)),
            "must share their snapshot",
        ),
        (_predict(output, delayed), "a quote cutoff of 10 minutes, not 5"),
        (_predict(output, datamart, *_pin("delayed_datamart", *datamart)), "of 5 minutes, not 10"),
        (_predict(output, (datamart[0], "0" * 64)), "pinned SHA-256"),
        (_predict(output, datamart, "last_year=2016"), "every requested year"),
        (_predict(output, datamart, "+winner.lightgbm.objective=binary"), "must name exactly"),
        (
            _evaluate(output, (predictions[0], "0" * 64), datamart, "score_years=[2014]"),
            "pinned SHA-256",
        ),
        (_evaluate(output, predictions, delayed, "score_years=[2014]"), "another datamart"),
        (_evaluate(output, predictions, datamart, "score_years=[2011,2012]"), "every scored year"),
        (_evaluate(output, predictions, datamart, "score_years=[2012,2014]"), "consecutive"),
    ]
    for (code, text), message in cases:
        assert (code, message in text) == (1, True), text
    assert not output.exists()


def test_changed_prediction_files_are_rejected(
    tmp_path: Path, predictions: tuple[Path, str], datamart: tuple[Path, str]
) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    for source in predictions[0].iterdir():
        (copy / source.name).write_bytes(source.read_bytes())
    table = pq.read_table(copy / "predictions.parquet")
    pq.write_table(table.slice(1), copy / "predictions.parquet")
    code, text = _evaluate(
        tmp_path / "scores", (copy, predictions[1]), datamart, "score_years=[2014]"
    )
    assert (code, "predictions.parquet differs" in text) == (1, True), text


@pytest.mark.parametrize(("error", "code"), [(RuntimeError("disk"), 1), (KeyboardInterrupt(), 130)])
def test_a_failure_publishes_nothing(
    tmp_path: Path,
    predictions: tuple[Path, str],
    datamart: tuple[Path, str],
    error: BaseException,
    code: int,
) -> None:
    with patch("data.saver.write_json.write_json", side_effect=error):
        assert _predict(tmp_path / "yearly", datamart)[0] == code
        actual, _ = _evaluate(tmp_path / "scores", predictions, datamart, "score_years=[2014]")
        assert actual == code
    assert list(tmp_path.iterdir()) == []
    existing = tmp_path / "existing"
    existing.mkdir()
    assert "output must be a new" in _predict(existing, datamart)[1]
    assert "output must be a new" in _evaluate(existing, predictions, datamart)[1]


def test_importing_the_commands_stays_light() -> None:
    script = (
        "import sys, cli.stage_models; "
        "print(sorted({'numpy', 'pyarrow', 'lightgbm', 'hydra', 'models'} & set(sys.modules)))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "[]"
