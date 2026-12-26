"""Tests for the fixed rules and the ordered columns."""

import json
from collections import Counter

from make_features.asof_history.contract import (
    ASOF_COLUMNS,
    BASE_COLUMNS,
    FIELD_COLUMNS,
    MARKET_COLUMNS,
    RELATIVE_NAMES,
    contract_metadata,
    contract_sha256,
)

# Raise RULE_VERSION before changing this value.
CONTRACT_SHA256 = "2dfd5699cc6de2812e63d3bcaf4e9d2498070c11ba92b0c7cfe079bda475445f"


def test_the_contract_is_the_accepted_version() -> None:
    assert contract_metadata()["rule_version"] == "asof_history_v1"
    assert contract_sha256() == CONTRACT_SHA256


def test_columns_are_unique_and_ordered_by_stage() -> None:
    names = [column.name for column in ASOF_COLUMNS]

    assert len(set(names)) == len(names) == 450
    assert (len(BASE_COLUMNS), len(FIELD_COLUMNS), len(MARKET_COLUMNS)) == (251, 142, 57)
    assert [name for name, _ in Counter(column.stage for column in ASOF_COLUMNS).items()] == [
        "base",
        "field",
        "market",
    ]
    assert (names[0], names[250], names[251], names[-1]) == (
        "kal_perf",
        "early_rel",
        "fn_now",
        "ent",
    )


def test_relative_columns_come_from_base_columns_that_are_not_counts() -> None:
    base = {column.name for column in BASE_COLUMNS}

    assert len(RELATIVE_NAMES) == 134
    assert set(RELATIVE_NAMES) <= base
    assert not [name for name in RELATIVE_NAMES if name.endswith(("_n", "_var"))]


def test_the_metadata_is_plain_json_and_names_every_constant() -> None:
    metadata = contract_metadata()

    json.dumps(metadata, allow_nan=False)
    constants = metadata["constants"]
    assert isinstance(constants, dict)
    assert constants["RESULT_DELAY_DAYS"] == 7
    assert constants["FIRST_TARGET_DATE"] == "2005-01-01"
    assert "RATINGS" not in constants
