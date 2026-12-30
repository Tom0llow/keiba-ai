"""Check the types of externally supplied configuration values."""

from __future__ import annotations

import re
from collections.abc import Mapping
from itertools import pairwise
from math import isfinite

_BOOTSTRAP_KEYS = {"resamples", "seed", "confidence"}


def require_integer(value: object, name: str) -> int:
    """Return an integer external value without accepting booleans."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value


def require_year(value: object, name: str) -> int:
    """Return a four-digit year."""
    year = require_integer(value, name)
    if not 1000 <= year <= 9999:
        raise ValueError(f"{name} must contain four-digit years")
    return year


def require_numbers(value: object, name: str) -> list[float]:
    """Return a list of finite numbers as floats without accepting booleans."""
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list of numbers")
    result: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not isfinite(item):
            raise ValueError(f"{name} must contain finite numbers")
        result.append(float(item))
    return result


def require_rising(values: list[float], name: str) -> list[float]:
    """Return numbers that strictly increase."""
    if any(left >= right for left, right in pairwise(values)):
        raise ValueError(f"{name} must be strictly increasing")
    return values


def require_probability_bands(value: object, name: str) -> list[float]:
    """Return band edges that rise from zero to one."""
    bands = require_numbers(value, name)
    if len(bands) < 2 or bands[0] != 0.0 or bands[-1] != 1.0:
        raise ValueError(f"{name} must start at zero and end at one")
    return require_rising(bands, name)


def require_consecutive_years(value: object, name: str) -> list[int]:
    """Return a nonempty list of years without a gap."""
    if not isinstance(value, list) or not value:
        raise ValueError(f"{name} must be a nonempty list")
    years = [require_year(year, name) for year in value]
    if any(right != left + 1 for left, right in pairwise(years)):
        raise ValueError(f"{name} must be consecutive")
    return years


def require_bootstrap(value: object) -> None:
    """Require the three settings of a bootstrap over races."""
    if not isinstance(value, dict) or set(value) != _BOOTSTRAP_KEYS:
        raise ValueError("bootstrap must contain resamples, seed and confidence")
    if require_integer(value["resamples"], "bootstrap.resamples") < 1:
        raise ValueError("bootstrap.resamples must be a positive integer")
    if require_integer(value["seed"], "bootstrap.seed") < 0:
        raise ValueError("bootstrap.seed must be a non-negative integer")
    (confidence,) = require_numbers([value["confidence"]], "bootstrap.confidence")
    if not 0.0 < confidence < 1.0:
        raise ValueError("bootstrap.confidence must be between zero and one")


def require_pinned_path(values: Mapping[str, object], name: str) -> None:
    """Require ``<name>_path`` with the SHA-256 of its manifest beside it."""
    path, digest = f"{name}_path", f"{name}_manifest_sha256"
    if not isinstance(values[path], str) or not values[path]:
        raise ValueError(f"{path} must be a nonempty string")
    sha256 = values[digest]
    if not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
        raise ValueError(f"{digest} must be a lowercase SHA-256 hex digest")
