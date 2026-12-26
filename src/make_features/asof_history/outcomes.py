"""Describe every finished start: speed figure, margin and result against the market.

Values belong to the start itself. Only ``history.PastStarts`` and ``ratings`` decide
which later race may see them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

import numpy as np

from make_features.asof_history.contract import (
    CURVE_BINS,
    CURVE_LAST_YEAR,
    DEFAULT_CLASS_LEVEL,
    FINISHED_CODES,
    FIRST_TARGET_DATE,
    MARGIN_CAP,
    NEVER_STARTED_CODES,
    PAR_EARLY_YEARS,
    PAR_FASTEST_RUNNERS,
    PAR_GOING_LIMIT,
    PAR_LAST_DAY,
    PAR_LAST_MONTH,
    PAR_YEARS,
    PLACED_POSITIONS,
    VARIANT_PRIOR_RACES,
    YOUNG_RACE_OFFSETS,
)
from make_features.asof_history.history import (
    BoolArray,
    FloatArray,
    IntArray,
    combine_codes,
    group_mean,
    group_median,
    group_sum,
)
from make_features.asof_history.source import DIRT, TURF, EntryTable, RaceTable, epoch_day


@dataclass(frozen=True)
class Outcomes:
    """Hold the values of each finished start, keyed by their contract names.

    ``started`` marks a start in a final race; ``finished`` one with a time and a
    finishing position. ``fitted`` keeps every number estimated from the data.
    """

    started: BoolArray
    finished: BoolArray
    card_size: IntArray
    values: Mapping[str, FloatArray]
    fitted: Mapping[str, FloatArray]


@dataclass(frozen=True)
class _RaceSpeed:
    par: FloatArray
    variant: FloatArray
    residual: FloatArray


def decided_races(races: RaceTable, entries: EntryTable) -> BoolArray:
    """Mark the final races whose runner rows really hold a winner.

    The race row and its runner rows arrive separately. Without this check, a race whose
    runners have no result yet would count as a defeat of every horse. A winner without a
    permanent number counts, although its row is left out of ``entries``.
    """
    return races.final & entries.has_winner


def describe_starts(races: RaceTable, entries: EntryTable) -> Outcomes:
    """Calculate the outcome values of every entry; unfinished ones are missing."""
    race, count = entries.race, len(races)
    final = decided_races(races, entries)[race]
    card_size = np.bincount(race, minlength=count)
    size = card_size[race].astype(np.float64)
    started = final & ~np.isin(entries.abnormal, NEVER_STARTED_CODES)
    finished = (
        final
        & np.isin(entries.abnormal, FINISHED_CODES)
        & (entries.finish > 0)
        & np.isfinite(entries.time)
    )
    flat = np.isin(races.surface[race], (TURF, DIRT))
    distance = races.distance[race]

    speed = _race_speed(races, entries, finished & flat)
    pace = entries.time / distance * 1000
    figure = np.where(finished & flat, -(pace - speed.par[race] - speed.variant[race]), np.nan)
    last3f = np.where(finished & flat, entries.last3f, np.nan)
    closing = group_mean(last3f, race, count)[race] - last3f

    clock = np.where(finished, entries.time, np.nan)
    fastest = np.full(count, np.inf)
    np.minimum.at(fastest, race[finished], entries.time[finished])
    margin = (clock - fastest[race]) / distance * 1000
    performance = -np.clip(margin, 0, MARGIN_CAP)
    against_field = performance - group_mean(performance, race, count)[race]

    others = np.maximum(size - 1, 1)
    finish = np.where(finished, entries.finish, np.nan)
    share = finish / (size + 1)
    inside = (share > 0) & (share < 1)
    logit = np.full(len(entries), np.nan)
    logit[inside] = -np.log(share[inside] / (1 - share[inside]))
    corners = [np.where(corner > 0, (corner - 1) / others, np.nan) for corner in entries.corners]
    early = corners[0]
    for corner in corners[1:]:
        early = np.where(np.isfinite(early), early, corner)

    log_share = _log_market_share(entries, started, count)
    won = np.where(started, (entries.finish == 1).astype(np.float64), np.nan)
    placed = np.where(
        started,
        ((entries.finish >= 1) & (entries.finish <= PLACED_POSITIONS)).astype(np.float64),
        np.nan,
    )
    relative_share = log_share - group_mean(log_share, race, count)[race]

    early_year = races.year[race] <= CURVE_LAST_YEAR
    knots, win_rate, place_rate = _outcome_curves(
        log_share, won, placed, early_year & flat & np.isfinite(log_share)
    )
    slope = _margin_line(
        relative_share,
        against_field,
        early_year & np.isfinite(against_field) & np.isfinite(relative_share),
    )
    priced = np.isfinite(log_share)
    filled = np.where(priced, log_share, 0.0)
    values = {
        "fig": figure,
        "l3rel": closing,
        "perf": performance,
        "perf_rel": against_field,
        "frank": (finish - 1) / others,
        "finish_logit": logit,
        "early": early,
        "forward": -early,
        "c4": corners[3],
        "lfq": log_share,
        "lfq_rel": relative_share,
        "win": won,
        "plc": placed,
        "wres": np.where(priced, won - np.interp(filled, knots, win_rate), np.nan),
        "pres": np.where(priced, placed - np.interp(filled, knots, place_rate), np.nan),
        "pfres": against_field - np.polyval(slope, relative_share),
        "cls": np.where(final, races.class_level[race], np.nan),
    }
    fitted = {
        "market_knots": knots,
        "win_rate": win_rate,
        "place_rate": place_rate,
        "margin_line": slope,
        "race_par": speed.par,
        "race_variant": speed.variant,
    }
    return Outcomes(started, finished, card_size, values, fitted)


def _race_speed(races: RaceTable, entries: EntryTable, timed: BoolArray) -> _RaceSpeed:
    """Compare each race with its course par of earlier years and with its own day."""
    count = len(races)
    rows = np.flatnonzero(timed)
    rows = rows[np.lexsort((entries.time[rows], entries.race[rows]))]
    race = entries.race[rows]
    size = np.bincount(race, minlength=count)
    rank = np.arange(len(rows)) - (np.cumsum(size) - size)[race]
    front = rank < PAR_FASTEST_RUNNERS
    fastest = group_mean(entries.time[rows][front], race[front], count)

    offset = np.select(
        [races.race_type == code for code, _ in YOUNG_RACE_OFFSETS],
        [value for _, value in YOUNG_RACE_OFFSETS],
        0.0,
    )
    level = np.where(np.isfinite(races.class_level), races.class_level, DEFAULT_CLASS_LEVEL)
    level = level + offset
    known = np.isfinite(fastest)
    course = course_codes(races)
    residual = np.full(count, np.nan)
    for year in np.unique(races.year[known]):
        base = known & (races.going <= PAR_GOING_LIMIT) & _par_period(races, int(year))
        target = known & (races.year == year)
        residual[target] = _against_par(races, course, level, fastest, base, target)

    day_key = combine_codes([races.day - races.day.min(initial=0), races.venue, races.surface])
    days = int(day_key.max(initial=0)) + 1
    seen = np.bincount(day_key[np.isfinite(residual)], minlength=days)
    variant = (group_median(residual, day_key, days) * seen / (seen + VARIANT_PRIOR_RACES))[day_key]
    par = fastest / races.distance * 1000 - residual
    return _RaceSpeed(par, np.where(known, variant, np.nan), residual)


def _par_period(races: RaceTable, year: int) -> BoolArray:
    """Select the earlier races whose times set the par of ``year``."""
    if year <= PAR_EARLY_YEARS[1]:
        return np.isin(races.year, PAR_EARLY_YEARS)
    period = (races.year >= year - PAR_YEARS) & (races.year < year)
    if year >= FIRST_TARGET_DATE.year:
        # Every race of the period is usable before the first meeting of the year.
        period &= races.day <= epoch_day(date(year - 1, PAR_LAST_MONTH, PAR_LAST_DAY))
    return period


def _against_par(
    races: RaceTable,
    course: IntArray,
    level: FloatArray,
    fastest: FloatArray,
    base: BoolArray,
    target: BoolArray,
) -> FloatArray:
    """Return seconds per 1000 m above par, after a class slope per surface."""
    courses = int(course.max(initial=0)) + 1
    par = group_median(fastest[base], course[base], courses)
    usual = group_mean(level[base], course[base], courses)
    excess = (fastest - par[course]) / races.distance * 1000
    contrast = level - usual[course]
    slopes = np.zeros(max(TURF, DIRT) + 1)
    for surface in (TURF, DIRT):
        fit = base & (races.surface == surface)
        if len(np.unique(contrast[fit])) > 1:
            slopes[surface] = np.polyfit(contrast[fit], excess[fit], 1)[0]
    return (excess - slopes[np.minimum(races.surface, DIRT)] * contrast)[target]


def course_codes(races: RaceTable) -> IntArray:
    """Code each combination of venue, track and distance."""
    return combine_codes(
        [
            races.venue,
            np.nan_to_num(races.track).astype(np.int64),
            np.nan_to_num(races.distance).astype(np.int64),
        ]
    )


def _log_market_share(entries: EntryTable, started: BoolArray, count: int) -> FloatArray:
    inverse = np.where(started, 1 / entries.final_odds, np.nan)
    total = group_sum(inverse, entries.race, count)[entries.race]
    return np.log(np.where(np.isfinite(inverse), inverse / np.where(total > 0, total, 1), np.nan))


def _outcome_curves(
    share: FloatArray, won: FloatArray, placed: FloatArray, rows: BoolArray
) -> tuple[FloatArray, FloatArray, FloatArray]:
    """Average outcomes in equal-count bins of the log market share."""
    if not np.any(rows):
        raise ValueError(f"history must include priced flat races up to {CURVE_LAST_YEAR}")
    x, win, place = share[rows], won[rows], placed[rows]
    edges = np.quantile(x, np.linspace(0, 1, CURVE_BINS + 1))
    order = np.argsort(x, kind="stable")
    x, win, place = x[order], win[order], place[order]
    low = np.searchsorted(x, edges[:-1], side="left")
    high = np.searchsorted(x, edges[1:], side="right")
    filled = high > low
    low, high = low[filled], high[filled]

    def mean(values: FloatArray) -> FloatArray:
        total = np.concatenate(([0.0], np.cumsum(values)))
        return np.asarray((total[high] - total[low]) / (high - low), dtype=np.float64)

    return mean(x), mean(win), mean(place)


def _margin_line(share: FloatArray, margin: FloatArray, rows: BoolArray) -> FloatArray:
    if len(np.unique(share[rows])) < 2:
        raise ValueError(f"history must include timed races up to {CURVE_LAST_YEAR}")
    return np.asarray(np.polyfit(share[rows], margin[rows], 1), dtype=np.float64)
