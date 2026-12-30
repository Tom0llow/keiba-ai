"""Write, validate and read every model of one purchase year (ADR-068).

An artifact is one directory: seven LightGBM text files, the betting rule values as
``fit-betting-rule`` published them, and ``manifest.json``, whose SHA-256 identifies it. Like
``pl_model.py`` this module owns its small byte I/O and imports neither ``data`` nor the CLI.
No file holds a loss: early stopping scores the year before the purchase year (ADR-062).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from typing import Final, cast

import numpy as np

from models.backends.lightgbm_stages import (
    StageBooster,
    booster_features,
    load_stage_booster,
    stage_booster_text,
)
from models.betting.policy import JST
from models.dataset.combination_arrays import POOLS, Pool, QuinellaQuotes, require_lengths
from models.dataset.stage_arrays import StageInputs
from models.experiments.combination_odds import OddsModel
from models.experiments.stage_final_fit import StageModelSet
from models.experiments.stage_models import PlaceModels, WinnerModel
from models.market.payout_ratio import PayoutRatio
from models.probability.trio_market_blend import TrioMarketBlend
from models.serialization.betting_rule import SavedRules, check_values_manifest

FORMAT: Final = "stage_model_artifact"
FORMAT_VERSION: Final = 1
MANIFEST_FILE: Final = "manifest.json"
RULE_FILE: Final = "betting_rule.json"
STAGE_BOOSTERS: Final = ("winner", "final_win_odds", "second", "third")
BOOSTERS: Final = (*STAGE_BOOSTERS, *POOLS)
_HEX64 = re.compile(r"[0-9a-f]{64}")
_KEYS = frozenset(
    {
        "format",
        "format_version",
        "purchase_year",
        "seed",
        "first_freeze_at",
        "label_usable_through",
        "lightgbm_version",
        "features",
        "boosters",
        "coefficients",
        "odds",
        "trio_blend",
        "betting_rule",
        "inputs",
        "config",
        "provenance",
    }
)
_BOOSTER_KEYS = frozenset({"file", "sha256", "iterations", "features"})
_FEATURE_KEYS = frozenset({"columns", "required"})
_COEFFICIENT_KEYS = frozenset(
    {
        "market_exponent",
        "market_blend",
        "win_blend",
        "second_exponent",
        "third_exponent",
        "market_second_exponent",
        "market_third_exponent",
    }
)
_ODDS_KEYS = frozenset({"train_rows", "early_stopping_rows", "payout_ratio"})
_RATIO_KEYS = frozenset({"edges", "ratios", "hits"})


@dataclass(frozen=True)
class StageModelRecord:
    """Hold what an artifact records besides the models and the rule values.

    ``inputs`` names the pinned datamart, predictions and values.
    """

    seed: int
    first_freeze_at: datetime
    inputs: Mapping[str, object]
    config: Mapping[str, object]
    provenance: Mapping[str, object]


@dataclass(frozen=True)
class StageModelArtifact:
    """Hold a validated artifact: the models, the rule values and the checks before a use."""

    manifest_sha256: str
    manifest: Mapping[str, object]
    seed: int
    first_freeze_at: datetime
    models: StageModelSet
    rules: SavedRules

    def require_inputs(self, inputs: StageInputs, quinella: QuinellaQuotes) -> None:
        """Require the training columns, and a value wherever some tree needs one.

        Raises:
            ValueError: If the columns or their order differ, the odds describe other races,
                or a value is missing that LightGBM would read as zero: one of
                ``required_columns``, or the freeze-time quinella of any pair (ADR-064).
        """
        if inputs.feature_names != self.models.winner.feature_names:
            raise ValueError("stage inputs must have the columns of the training, in their order")
        required = set(self.models.required_columns)
        missing = [
            name
            for name, absent in zip(
                inputs.feature_names, np.isnan(inputs.features).any(axis=0).tolist(), strict=True
            )
            if absent and name in required
        ]
        if missing:
            raise ValueError(f"stage inputs miss values that the trees need: {missing!r}")
        if quinella.race_ids != inputs.race_ids:
            raise ValueError("the quinella odds must describe the races of the stage inputs")
        require_lengths("quinella", quinella.odds, inputs.sizes)
        if not all(np.all(np.isfinite(odds)) for odds in quinella.odds):
            raise ValueError("a pair of runners has no freeze-time quinella odds")

    def require_freeze(self, freeze_at: datetime) -> None:
        """Require a race of the purchase year (JST), at its first freeze or later.

        Every result the models used became usable before that time, and the rule values
        belong to that year only.
        """
        if freeze_at.utcoffset() is None:
            raise ValueError("freeze_at must have a time zone")
        if freeze_at < self.first_freeze_at:
            raise ValueError("the race freezes before the purchase year of the stage models")
        if freeze_at.astimezone(JST).year != self.models.purchase_year:
            raise ValueError("the race freezes after the purchase year of the stage models")


def boosters_of(models: StageModelSet) -> dict[str, StageBooster]:
    """Return the seven boosters by their file names without the suffix."""
    return {
        "winner": models.winner.winner,
        "final_win_odds": models.winner.final_win_odds,
        "second": models.places.second,
        "third": models.places.third,
        **{pool: models.odds[pool].booster for pool in POOLS},
    }


def write_stage_model(
    directory: Path, record: StageModelRecord, models: StageModelSet, rule_values: bytes
) -> str:
    """Write the artifact into an existing empty directory and return its manifest SHA-256.

    ``rule_values`` are the bytes of the values manifest that ``record.inputs`` pins; they
    are checked and copied. The caller owns the directory, removes it on failure and publishes it on success.

    Raises:
        ValueError: If the directory is missing or not empty, the values are not the pinned
            ones or belong to another purchase year or first freeze, or the manifest is not
            strict JSON.
    """
    if not directory.is_dir() or any(directory.iterdir()):
        raise ValueError("stage model staging must be an existing empty directory")
    rules = _rules(rule_values)
    _require_pinned_values(record.inputs, hashlib.sha256(rule_values).hexdigest())
    if (rules.purchase_year, rules.first_freeze_at) != (
        models.purchase_year,
        record.first_freeze_at,
    ):
        raise ValueError("the rule values belong to another purchase year or first freeze")
    entries: dict[str, object] = {}
    for name, booster in boosters_of(models).items():
        content = stage_booster_text(booster).encode("utf-8")
        _write(directory / f"{name}.txt", content)
        entries[name] = {
            "file": f"{name}.txt",
            "sha256": hashlib.sha256(content).hexdigest(),
            "iterations": booster.iterations,
            "features": booster_features(booster),
        }
    _write(directory / RULE_FILE, rule_values)
    winner, places = models.winner, models.places
    manifest = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "purchase_year": models.purchase_year,
        "seed": record.seed,
        "first_freeze_at": record.first_freeze_at.isoformat(),
        "label_usable_through": models.label_usable_through.isoformat(),
        "lightgbm_version": version("lightgbm"),
        "features": {
            "columns": list(winner.feature_names),
            "required": list(models.required_columns),
        },
        "boosters": entries,
        "coefficients": {
            "market_exponent": winner.market_exponent,
            "market_blend": list(winner.market_blend),
            "win_blend": list(places.win_blend),
            "second_exponent": places.second_exponent,
            "third_exponent": places.third_exponent,
            "market_second_exponent": places.market_second_exponent,
            "market_third_exponent": places.market_third_exponent,
        },
        "odds": {
            pool: {
                "train_rows": model.train_rows,
                "early_stopping_rows": model.early_stopping_rows,
                "payout_ratio": {
                    "edges": list(model.payout_ratio.edges),
                    "ratios": list(model.payout_ratio.ratios),
                    "hits": list(model.payout_ratio.hits),
                },
            }
            for pool, model in models.odds.items()
        },
        "trio_blend": {"model": models.trio_blend.model, "market": models.trio_blend.market},
        "betting_rule": {
            "file": RULE_FILE,
            "sha256": hashlib.sha256(rule_values).hexdigest(),
        },
        "inputs": dict(record.inputs),
        "config": dict(record.config),
        "provenance": dict(record.provenance),
    }
    payload = (json.dumps(manifest, sort_keys=True, allow_nan=False) + "\n").encode("ascii")
    _write(directory / MANIFEST_FILE, payload)
    return hashlib.sha256(payload).hexdigest()


def read_stage_model(path: Path, *, expected_manifest_sha256: str) -> StageModelArtifact:
    """Read and validate an artifact pinned by its manifest SHA-256.

    Raises:
        ValueError: If the identity, the file set, a digest, the running LightGBM version or
            a value differs from what the manifest records.
    """
    if _HEX64.fullmatch(expected_manifest_sha256) is None:
        raise ValueError("expected_manifest_sha256 must be 64 lowercase hex digits")
    names = {MANIFEST_FILE, RULE_FILE, *(f"{name}.txt" for name in BOOSTERS)}
    if not path.is_dir() or {item.name for item in path.iterdir()} != names:
        raise ValueError("a stage model directory must hold exactly the files of the format")
    content = (path / MANIFEST_FILE).read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_manifest_sha256:
        raise ValueError("stage model manifest differs from its pinned SHA-256")
    manifest = _keys(json.loads(content), _KEYS, "manifest")
    if manifest["format"] != FORMAT or manifest["format_version"] != FORMAT_VERSION:
        raise ValueError("unsupported stage model format")
    running = version("lightgbm")
    if manifest["lightgbm_version"] != running:
        trained = manifest["lightgbm_version"]
        raise ValueError(f"the stage models were trained with LightGBM {trained}, not {running}")
    entries = _keys(manifest["boosters"], frozenset(BOOSTERS), "boosters")
    boosters: dict[str, StageBooster] = {}
    for name in BOOSTERS:
        entry = _keys(entries[name], _BOOSTER_KEYS, name)
        if entry["file"] != f"{name}.txt":
            raise ValueError(f"{name} names another file")
        text = _verified(path / f"{name}.txt", entry["sha256"])
        boosters[name] = load_stage_booster(
            text.decode("utf-8"),
            iterations=cast(int, entry["iterations"]),
            features=cast(int, entry["features"]),
        )
    rule = _keys(manifest["betting_rule"], frozenset({"file", "sha256"}), "betting_rule")
    rules = _rules(_verified(path / RULE_FILE, rule["sha256"]))
    _require_pinned_values(cast(Mapping[str, object], manifest["inputs"]), rule["sha256"])
    year = cast(int, manifest["purchase_year"])
    first_freeze_at, usable_through = (
        datetime.fromisoformat(cast(str, manifest[name]))
        for name in ("first_freeze_at", "label_usable_through")
    )
    if first_freeze_at.utcoffset() is None or usable_through.utcoffset() is None:
        raise ValueError("stage model times must have a time zone")
    if (rules.purchase_year, rules.first_freeze_at) != (year, first_freeze_at):
        raise ValueError("the rule values belong to another purchase year or first freeze")
    if usable_through >= first_freeze_at:
        raise ValueError("a result of the training was not usable at the first freeze")
    return StageModelArtifact(
        manifest_sha256=expected_manifest_sha256,
        manifest=manifest,
        seed=cast(int, manifest["seed"]),
        first_freeze_at=first_freeze_at,
        models=_models(manifest, boosters, year, usable_through),
        rules=rules,
    )


def _models(
    manifest: Mapping[str, object],
    boosters: Mapping[str, StageBooster],
    purchase_year: int,
    label_usable_through: datetime,
) -> StageModelSet:
    features = _keys(manifest["features"], _FEATURE_KEYS, "features")
    columns, required = (tuple(cast(list[str], features[name])) for name in ("columns", "required"))
    if set(required) - set(columns):
        raise ValueError("the required columns name an unknown one")
    values = _keys(manifest["coefficients"], _COEFFICIENT_KEYS, "coefficients")
    blend = _keys(manifest["trio_blend"], frozenset({"model", "market"}), "trio_blend")
    odds_entries = _keys(manifest["odds"], frozenset(POOLS), "odds")
    odds: dict[Pool, OddsModel] = {}
    for pool in POOLS:
        entry = _keys(odds_entries[pool], _ODDS_KEYS, f"odds.{pool}")
        ratio = _keys(entry["payout_ratio"], _RATIO_KEYS, f"odds.{pool}.payout_ratio")
        odds[pool] = OddsModel(
            pool,
            boosters[pool],
            PayoutRatio(
                tuple(cast(list[float], ratio["edges"])),
                tuple(cast(list[float], ratio["ratios"])),
                tuple(cast(list[int], ratio["hits"])),
            ),
            cast(int, entry["train_rows"]),
            cast(int, entry["early_stopping_rows"]),
        )
    first, second = cast(list[float], values["market_blend"])
    log_win, log_share, log_final = cast(list[float], values["win_blend"])
    return StageModelSet(
        purchase_year=purchase_year,
        winner=WinnerModel(
            cast(float, values["market_exponent"]),
            (first, second),
            boosters["winner"],
            boosters["final_win_odds"],
            columns,
        ),
        places=PlaceModels(
            win_blend=(log_win, log_share, log_final),
            second_exponent=cast(float, values["second_exponent"]),
            third_exponent=cast(float, values["third_exponent"]),
            market_second_exponent=cast(float, values["market_second_exponent"]),
            market_third_exponent=cast(float, values["market_third_exponent"]),
            second=boosters["second"],
            third=boosters["third"],
            feature_names=columns,
        ),
        odds=odds,
        trio_blend=TrioMarketBlend(cast(float, blend["model"]), cast(float, blend["market"])),
        required_columns=required,
        label_usable_through=label_usable_through,
    )


def _require_pinned_values(inputs: Mapping[str, object], sha256: object) -> None:
    """Require that the copied rule values are the ones the inputs name."""
    values = inputs.get("rule_values")
    if not isinstance(values, Mapping) or values.get("manifest_sha256") != sha256:
        raise ValueError("the rule values differ from the ones the inputs pin")


def _rules(content: bytes) -> SavedRules:
    return check_values_manifest(json.loads(content))[1]


def _verified(path: Path, sha256: object) -> bytes:
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != sha256:
        raise ValueError(f"{path.name} differs from the stage model manifest")
    return content


def _keys(value: object, expected: frozenset[str], name: str) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(f"stage model {name} has missing or unsupported keys")
    return value


def _write(path: Path, content: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


__all__ = [
    "BOOSTERS",
    "FORMAT",
    "FORMAT_VERSION",
    "StageModelArtifact",
    "StageModelRecord",
    "boosters_of",
    "read_stage_model",
    "write_stage_model",
]
