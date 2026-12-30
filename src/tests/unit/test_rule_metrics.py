"""Tests for the yearly summary of purchases."""

import numpy as np
import pytest

from models.evaluation.rule_metrics import RacePurchase, purchase_metrics


def _race(*tickets: tuple[int, int, int, int, bool]) -> RacePurchase:
    pools, sides, stakes, receipts, won = zip(*tickets, strict=True)
    return RacePurchase(
        np.array(pools), np.array(sides), np.array(stakes), np.array(receipts), np.array(won)
    )


def test_totals_streaks_and_drawdown_of_a_year() -> None:
    purchases = [
        _race((0, 0, 200, 500, True), (1, 1, 100, 0, False)),
        _race((1, 0, 300, 0, False)),
        # A refund returns the stake but is no hit.
        _race((3, 1, 100, 100, False)),
        _race((2, 0, 400, 0, False)),
        _race((2, 1, 100, 250, True), (1, 0, 200, 600, True)),
        _race((0, 1, 100, 0, False)),
    ]
    result = purchase_metrics(purchases)
    assert result["stake_yen"] == 1_500
    assert result["receipt_yen"] == 1_450
    assert result["recovery_rate"] == pytest.approx(1_450 / 1_500)
    assert result["net_yen"] == -50
    assert (result["purchased_races"], result["hit_races"]) == (6, 2)
    assert result["hit_rate"] == pytest.approx(2 / 6)
    # The balance runs 200, -100, -100, -500, 50, -50.
    assert result["maximum_drawdown_yen"] == 700
    assert result["maximum_consecutive_losses"] == 3
    pools = result["pools"]
    assert isinstance(pools, dict)
    assert pools["quinella"] == {
        "tickets": 3,
        "hits": 1,
        "stake_yen": 600,
        "receipt_yen": 600,
        "recovery_rate": 1.0,
    }
    assert pools["trio"]["hits"] == 0
    sides = result["sides"]
    assert isinstance(sides, dict)
    assert {name: row["stake_yen"] for name, row in sides.items()} == {"main": 1_100, "cover": 400}


def test_the_drawdown_starts_at_zero_and_an_empty_year_has_no_rates() -> None:
    assert purchase_metrics([_race((0, 0, 300, 0, False))])["maximum_drawdown_yen"] == 300
    empty = purchase_metrics([])
    assert (empty["stake_yen"], empty["recovery_rate"], empty["hit_rate"]) == (0, None, None)
    assert (empty["maximum_drawdown_yen"], empty["maximum_consecutive_losses"]) == (0, 0)
