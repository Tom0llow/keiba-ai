"""Check the types of externally supplied configuration values."""

from __future__ import annotations

from math import isfinite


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
