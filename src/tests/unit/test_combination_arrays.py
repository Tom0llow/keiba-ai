"""Tests for converting the combination tables into arrays."""

import numpy as np
import pyarrow as pa
import pytest

from make_datamart.tables.asof import COMBINATION_SCHEMA
from models.serialization.combination_arrays import (
    combination_outcomes_from_table,
    quinella_quotes_from_table,
)
from tests.stage_fixtures import combination_table, quinella_table, stage_world

WORLD = stage_world([2014], races_per_year=4, sizes=(5, 8))
RACES = range(4)
IDS, SIZES = WORLD.inputs.race_ids, WORLD.inputs.sizes


def test_lists_follow_the_race_order_of_the_inputs() -> None:
    shuffled = [2, 0, 3, 1]
    quotes = quinella_quotes_from_table(quinella_table(WORLD, shuffled), IDS, SIZES)
    outcomes = combination_outcomes_from_table(combination_table(WORLD, shuffled), IDS, SIZES)
    rows = combination_table(WORLD, RACES).to_pylist()

    assert quotes.race_ids == outcomes.race_ids == IDS
    for race, row in enumerate(rows):
        expected = quinella_table(WORLD, [race])["odds"][0].as_py()
        np.testing.assert_allclose(quotes.odds[race], expected)
        np.testing.assert_allclose(
            outcomes.final_odds["trio"][race], np.array(row["final_trio_odds"], dtype=float)
        )
        middle = np.sqrt(np.array(row["final_wide_low"]) * np.array(row["final_wide_high"]))
        np.testing.assert_allclose(outcomes.final_odds["wide"][race], middle)
        paid = outcomes.payouts["trio"][race]
        assert paid is not None
        np.testing.assert_array_equal(paid, row["trio_payouts"])


def test_missing_odds_are_nan_and_an_unsettled_race_has_no_payouts() -> None:
    rows = combination_table(WORLD, RACES).to_pylist()
    rows[1]["final_quinella_odds"][3] = None
    rows[1].update(
        payout_status="special_payout",
        win_payouts=None,
        quinella_payouts=None,
        wide_payouts=None,
        trio_payouts=None,
    )
    table = pa.Table.from_pylist(rows, schema=COMBINATION_SCHEMA)
    outcomes = combination_outcomes_from_table(table, IDS, SIZES)

    assert np.flatnonzero(np.isnan(outcomes.final_odds["quinella"][1])).tolist() == [3]
    assert outcomes.payout_status == ("final", "special_payout", "final", "final")
    for pool in outcomes.payouts.values():
        assert [values is None for values in pool] == [False, True, False, False]
    # The neighbours keep their own lists.
    np.testing.assert_array_equal(outcomes.payouts["win"][2], rows[2]["win_payouts"])


def test_other_races_and_other_field_sizes_are_rejected() -> None:
    quinella, results = quinella_table(WORLD, RACES), combination_table(WORLD, RACES)
    with pytest.raises(ValueError, match="exactly the expected races"):
        quinella_quotes_from_table(quinella, IDS[:3], SIZES[:3])
    with pytest.raises(ValueError, match="exactly the expected races"):
        combination_outcomes_from_table(results.slice(0, 3), IDS, SIZES)
    with pytest.raises(ValueError, match="one value per combination"):
        quinella_quotes_from_table(quinella, IDS, SIZES[::-1])
    with pytest.raises(ValueError, match="one value per combination"):
        combination_outcomes_from_table(results, IDS, SIZES[::-1])
