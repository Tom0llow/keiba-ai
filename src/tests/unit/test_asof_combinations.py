"""Tests for the fixed order of the pairs and triples of a race."""

from itertools import combinations

import numpy as np
import pytest

from make_features.asof_history.combinations import runner_pairs, runner_trios


@pytest.mark.parametrize("size", [3, 5, 18])
def test_combinations_follow_the_dictionary_order(size: int) -> None:
    pairs = np.stack(runner_pairs(size), axis=1).tolist()
    trios = np.stack(runner_trios(size), axis=1).tolist()
    assert [tuple(pair) for pair in pairs] == list(combinations(range(size), 2))
    assert [tuple(trio) for trio in trios] == list(combinations(range(size), 3))


def test_a_shared_order_cannot_be_changed() -> None:
    with pytest.raises(ValueError, match="read-only"):
        runner_pairs(4)[0][0] = 3
