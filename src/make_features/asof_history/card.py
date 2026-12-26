"""Calculate every base column: what is known about a card before its race day.

The base step receives no odds publication, so nothing here can depend on the market
of the target race.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from make_features.asof_history.contract import (
    BASE_COLUMNS,
    DAYS_PER_MONTH,
    DISTANCE_BAND_EDGES,
    FIGURE_SPREAD_MINIMUM,
    GATE_GROUPS,
    OLDER_LAGS,
    POSITION_BAND_EDGES,
    RATINGS,
    RECENT_FIGURES,
    RECENT_LAGS,
    REST_BAND_EDGES,
    REST_WITHOUT_START,
    SPREAD_FIGURES,
    WESTERN_VENUES,
    WINDOWS,
    WORKOUTS,
    value_suffix,
)
from make_features.asof_history.history import (
    BoolArray,
    FloatArray,
    IntArray,
    PastStarts,
    combine_codes,
    group_mean,
)
from make_features.asof_history.outcomes import Outcomes, course_codes, describe_starts
from make_features.asof_history.ratings import RatingKeys, rate
from make_features.asof_history.source import (
    DIRT,
    TURF,
    EntryTable,
    RaceTable,
    WorkoutTable,
)
from make_features.asof_history.workouts import summarize_workouts

_EASTERN, _WESTERN = 1.0, 2.0


@dataclass(frozen=True)
class BaseFeatures:
    """Hold the base columns of every requested entry as one float32 matrix.

    ``entry`` indexes the entry table; column ``i`` is ``contract.BASE_COLUMNS[i]``.
    """

    entry: IntArray
    values: np.ndarray[tuple[int, int], np.dtype[np.float32]]
    fitted: Mapping[str, FloatArray]


def calculate_base(
    races: RaceTable,
    entries: EntryTable,
    workouts: Mapping[str, WorkoutTable],
    targets: BoolArray,
) -> BaseFeatures:
    """Calculate the base columns of every entry whose race is a target.

    ``targets`` marks races of the race table. History is always the whole table; the
    result boundary alone decides what a target may see.
    """
    outcomes = describe_starts(races, entries)
    columns: dict[str, FloatArray] = {}
    columns.update(_rating_columns(races, entries, outcomes))
    race = entries.race
    count = len(races)
    forward = columns["kal_early"] - group_mean(columns["kal_early"], race, count)[race]
    columns["early_rel"] = -forward
    columns.update(_lag_columns(races, entries, outcomes))
    columns.update(_window_columns(races, entries, outcomes, columns, forward))
    for spec in WORKOUTS:
        columns.update(
            summarize_workouts(spec.tag, workouts[spec.tag], entries.horse, races.day[race])
        )
    columns.update(_card_columns(races, entries, outcomes))
    chosen = np.flatnonzero(targets[race])
    values = np.empty((len(chosen), len(BASE_COLUMNS)), dtype=np.float32)
    for position, column in enumerate(BASE_COLUMNS):
        values[:, position] = columns[column.name][chosen]
    return BaseFeatures(chosen, values, outcomes.fitted)


def _rating_columns(
    races: RaceTable, entries: EntryTable, outcomes: Outcomes
) -> dict[str, FloatArray]:
    race = entries.race
    surface = races.surface[race]
    size = np.bincount(race, minlength=len(races))
    present = size > 0
    keys = RatingKeys(
        race_start=(np.cumsum(size) - size)[present],
        day=races.day[race],
        horse=entries.horse,
        jockey=entries.jockey,
        card_jockey=entries.card_jockey,
        trainer=entries.trainer,
        sire=entries.sire,
    )
    surfaces = {"flat": (TURF, DIRT), "turf": (TURF,), "dirt": (DIRT,)}
    columns: dict[str, FloatArray] = {}
    for spec in RATINGS:
        used = np.isin(surface, surfaces[spec.surface])
        # The market score exists for every starter; the others need a finish.
        used &= outcomes.started if spec.score == "lfq_rel" else outcomes.finished
        rated = rate(keys, spec, outcomes.values[spec.score], used)
        columns[f"kal_{spec.tag}"] = rated.mean
        columns[f"kal_{spec.tag}_var"] = rated.variance
        columns[f"kal_{spec.tag}_j"] = rated.jockey
        columns[f"kal_{spec.tag}_t"] = rated.trainer
    dirt = surface == DIRT
    columns["kal_surf"] = np.where(dirt, columns["kal_dirt"], columns["kal_turf"])
    columns["kal_surf_var"] = np.where(dirt, columns["kal_dirt_var"], columns["kal_turf_var"])
    return columns


def _lag_columns(
    races: RaceTable, entries: EntryTable, outcomes: Outcomes
) -> dict[str, FloatArray]:
    race = entries.race
    day = races.day[race]
    past = PastStarts(key=entries.horse, lookup=entries.horse, day=day, is_start=outcomes.started)
    columns = {
        "nstart": past.count.astype(np.float64),
        "rest": day - past.lag(day, 1),
    }
    for steps in range(1, 6):
        for name in RECENT_LAGS if steps <= 3 else OLDER_LAGS:
            columns[f"{name}_l{steps}"] = past.lag(outcomes.values[name], steps)
    surface = races.surface[race].astype(np.float64)
    level = races.class_level[race]
    jockey, trainer = past.lag_code(entries.jockey, 1), past.lag_code(entries.trainer, 1)
    columns.update(
        d_dist=races.distance[race] - past.lag(races.distance[race], 1),
        d_futan=entries.card_weight - past.lag(entries.weight, 1),
        d_surf=surface - past.lag(surface, 1),
        same_jockey=np.where(jockey >= 0, entries.card_jockey == jockey, np.nan),
        same_trainer=np.where(trainer >= 0, entries.trainer == trainer, np.nan),
        d_blinker=entries.blinker - past.lag(entries.blinker, 1),
        p_fn=past.lag(outcomes.card_size[race], 1),
        p_ijyo=past.lag(entries.abnormal, 1),
        d_cls=level - past.lag(level, 1),
        c4gain_l1=past.lag(outcomes.values["c4"], 1) - columns["frank_l1"],
    )
    figures = np.stack(
        [past.lag(outcomes.values["fig"], steps) for steps in range(1, SPREAD_FIGURES + 1)], axis=1
    )
    columns.update(_figure_summary(figures))
    return columns


def _figure_summary(figures: FloatArray) -> dict[str, FloatArray]:
    known = np.isfinite(figures)
    recent = known[:, :RECENT_FIGURES]
    best = np.where(recent, figures[:, :RECENT_FIGURES], -np.inf).max(axis=1)
    seen, total = recent.sum(axis=1), known.sum(axis=1)
    filled = np.where(known, figures, 0.0)
    missing = np.full(len(figures), np.nan)
    mean = np.divide(
        filled[:, :RECENT_FIGURES].sum(axis=1), seen, out=missing.copy(), where=seen > 0
    )
    centre = filled.sum(axis=1) / np.maximum(total, 1)
    squares = np.where(known, (figures - centre[:, None]) ** 2, 0.0).sum(axis=1)
    spread = np.sqrt(squares / np.maximum(total - 1, 1))
    return {
        "fig_max5": np.where(seen > 0, best, np.nan),
        "fig_mean5": mean,
        "fig_std5": np.where(total >= FIGURE_SPREAD_MINIMUM, spread, np.nan),
    }


def _window_columns(
    races: RaceTable,
    entries: EntryTable,
    outcomes: Outcomes,
    columns: Mapping[str, FloatArray],
    forward: FloatArray,
) -> dict[str, FloatArray]:
    race = entries.race
    size = outcomes.card_size[race]
    distance = races.distance[race]
    keys: dict[str, IntArray] = {
        "horse": entries.horse,
        "jockey": entries.jockey,
        "trainer": entries.trainer,
        "owner": entries.owner,
        "breeder": entries.breeder,
        "sire": entries.sire,
        "dam": entries.dam,
        "dam_sire": entries.dam_sire,
        "venue": races.venue[race],
        "surface": races.surface[race],
        "turn": races.turn[race],
        "course": course_codes(races)[race],
        "rail": races.rail[race],
        "distance_band": _band(distance, DISTANCE_BAND_EDGES),
        "rest_band": np.digitize(
            np.nan_to_num(columns["rest"], nan=REST_WITHOUT_START), REST_BAND_EDGES
        ),
        "first_start": (columns["nstart"] > 0).astype(np.int64),
        "gate_quarter": np.ceil(entries.number / size * GATE_GROUPS).astype(np.int64),
        "position_band": _band(forward, POSITION_BAND_EDGES),
    }
    result: dict[str, FloatArray] = {}
    for spec in WINDOWS:
        key = combine_codes([keys[name] for name in spec.keys])
        lookup = key
        if "jockey" in spec.keys:
            card = {**keys, "jockey": entries.card_jockey}
            both = combine_codes([np.concatenate((keys[name], card[name])) for name in spec.keys])
            key, lookup = both[: len(race)], both[len(race) :]
        past = PastStarts(key=key, lookup=lookup, day=races.day[race], is_start=races.final[race])
        for position, value in enumerate(spec.values):
            mean, seen = past.window_mean(outcomes.values[value], days=spec.days, prior=spec.prior)
            result[f"{spec.tag}_{value_suffix(value)}"] = mean
            if position == 0:
                result[f"{spec.tag}_n"] = seen.astype(np.float64)
    return result


def _band(values: FloatArray, edges: tuple[float, ...]) -> IntArray:
    """Number right-closed bands from zero; values outside every band share the last code."""
    band = np.searchsorted(np.asarray(edges), values, side="left") - 1
    outside = ~((values > edges[0]) & (values <= edges[-1]))
    return np.where(outside, len(edges), band).astype(np.int64)


def _card_columns(
    races: RaceTable, entries: EntryTable, outcomes: Outcomes
) -> dict[str, FloatArray]:
    race = entries.race
    size = outcomes.card_size[race].astype(np.float64)
    region = entries.region
    expected = np.where(np.isin(races.venue[race], WESTERN_VENUES), _WESTERN, _EASTERN)
    return {
        "uma": entries.number,
        "waku": entries.bracket,
        "sex": entries.sex,
        "age": entries.age,
        "futan": entries.card_weight,
        "blinker": entries.blinker,
        "minarai": entries.card_apprentice,
        "dist": races.distance[race],
        "track": races.track[race],
        "surf": races.surface[race].astype(np.float64),
        "cls": races.class_level[race],
        "syubetu": races.race_type[race],
        "jyuryo": races.weight_rule[race],
        "turn": races.turn[race].astype(np.float64),
        "kaiji": races.meeting[race],
        "nichiji": races.meeting_day[race],
        "rno": races.number[race],
        "fn": size,
        "agem": entries.age_days / DAYS_PER_MONTH,
        "prize": races.prize[race],
        "tozai": region,
        "jyo": races.venue[race].astype(np.float64),
        "ug": (entries.number - 1) / np.maximum(size - 1, 1),
        "month": races.month[race].astype(np.float64),
        "tozai_away": np.where(np.isin(region, (_EASTERN, _WESTERN)), region != expected, np.nan),
    }
