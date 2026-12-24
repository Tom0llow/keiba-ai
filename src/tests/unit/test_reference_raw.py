"""Tests for grouping and de-duplicating raw rows by their race key."""

import pytest

from make_features.reference_raw import distinct_rows, rows_by_race

Row = dict[str, object]


def _row(race_number: str, **values: object) -> Row:
    return {
        "idYear": "2026",
        "idMonthDay": "0104",
        "idJyoCD": "06",
        "idKaiji": "01",
        "idNichiji": "01",
        "idRaceNum": race_number,
        **values,
    }


def test_rows_by_race_keeps_the_input_order_of_races_and_rows() -> None:
    rows = [_row("11", n=1), _row("02", n=2), _row("11", n=3), _row("02", n=2)]
    grouped = rows_by_race(rows)
    assert list(grouped) == ["2026010406010111", "2026010406010102"]
    assert grouped["2026010406010111"] == [rows[0], rows[2]]
    assert grouped["2026010406010102"] == [rows[1], rows[3]]
    assert grouped["2026010406010111"][0] is rows[0]


def test_rows_by_race_accepts_no_rows() -> None:
    assert rows_by_race([]) == {}


@pytest.mark.parametrize("value", [None, 11])
def test_rows_by_race_rejects_an_incomplete_race_key(value: object) -> None:
    with pytest.raises(ValueError, match="incomplete raw race key"):
        rows_by_race([_row("11"), {**_row("11"), "idRaceNum": value}])


def test_rows_by_race_rejects_a_missing_key_column_and_a_malformed_key() -> None:
    missing = _row("11")
    del missing["idKaiji"]
    with pytest.raises(ValueError, match="incomplete raw race key"):
        rows_by_race([missing])
    with pytest.raises(ValueError, match="complete 16-digit race key"):
        rows_by_race([_row("1")])


def test_distinct_rows_counts_identical_copies_once_in_first_seen_order() -> None:
    first, second = _row("11", odds="0012"), _row("11", odds="0013")
    copy = dict(reversed(first.items()))
    result = distinct_rows([first, second, copy, dict(second)])
    assert result == [first, second]
    assert result[0] is first
    assert result[1] is second


def test_distinct_rows_keeps_rows_that_differ_in_a_value_or_a_column() -> None:
    rows = [_row("11", odds="0012"), _row("11", odds=None), _row("11")]
    assert distinct_rows(rows) == rows
    assert distinct_rows([]) == []
