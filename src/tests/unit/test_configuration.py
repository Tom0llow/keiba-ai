"""Tests for shared physical TOML loading and path resolution."""

from pathlib import Path

import pytest

from configuration.path_resolver import resolve_path
from configuration.value_checks import require_integer, require_numbers, require_year


def test_common_paths_resolve_relative_absolute_and_home(tmp_path: Path) -> None:
    config = tmp_path / "config" / "data.toml"
    assert resolve_path(config, "../raw/race.db", field="raw") == tmp_path / "raw" / "race.db"
    assert resolve_path(config, str(tmp_path), field="raw") == tmp_path
    assert resolve_path(config, "~/race.db", field="raw") == Path.home() / "race.db"


@pytest.mark.parametrize("value", [None, "", "  ", 7, False])
def test_common_paths_preserve_field_specific_errors(tmp_path: Path, value: object) -> None:
    with pytest.raises(ValueError, match=r"\[paths\].raw_db must be a non-empty string"):
        resolve_path(tmp_path / "data.toml", value, field="[paths].raw_db")


def test_require_integer_returns_the_value() -> None:
    assert require_integer(0, "seed") == 0
    assert require_integer(-3, "seed") == -3


@pytest.mark.parametrize("value", [True, False, 1.0, "1", None, [1]])
def test_require_integer_rejects_other_types(value: object) -> None:
    with pytest.raises(ValueError, match=r"^policy\.unit_yen must be an integer$"):
        require_integer(value, "policy.unit_yen")


@pytest.mark.parametrize("year", [1000, 2026, 9999])
def test_require_year_returns_a_four_digit_year(year: int) -> None:
    assert require_year(year, "test_years") == year


@pytest.mark.parametrize("value", [999, 10000, -2026])
def test_require_year_rejects_years_without_four_digits(value: int) -> None:
    with pytest.raises(ValueError, match=r"^test_years must contain four-digit years$"):
        require_year(value, "test_years")


def test_require_year_rejects_a_non_integer_first() -> None:
    with pytest.raises(ValueError, match=r"^test_years must be an integer$"):
        require_year("2026", "test_years")


def test_require_numbers_returns_floats_in_order() -> None:
    result = require_numbers([2, 1.5, 0], "bands")
    assert result == [2.0, 1.5, 0.0]
    assert all(type(number) is float for number in result)
    assert require_numbers([], "bands") == []


@pytest.mark.parametrize("value", [None, 1.0, "1.0", (1.0, 2.0), {"a": 1.0}])
def test_require_numbers_rejects_a_value_that_is_not_a_list(value: object) -> None:
    with pytest.raises(ValueError, match=r"^bands must be a list of numbers$"):
        require_numbers(value, "bands")


@pytest.mark.parametrize("item", [True, "1", None, float("nan"), float("inf"), float("-inf")])
def test_require_numbers_rejects_an_item_that_is_not_a_finite_number(item: object) -> None:
    with pytest.raises(ValueError, match=r"^bands must contain finite numbers$"):
        require_numbers([1.0, item], "bands")
