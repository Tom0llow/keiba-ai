"""Read the market of one race as it stood at freeze and decide who runs.

A runner is a card horse with a win price in the last publication at least
``FREEZE_OFFSET_MINUTES`` before the start. A horse excluded later still counts,
because nobody could know that at freeze.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

from make_features.asof_history.combinations import pair_places, runner_pairs
from make_features.asof_history.contract import (
    DETAILED_LEADS,
    FREEZE_OFFSET_MINUTES,
    MARKET_COLUMNS,
    MINIMUM_RUNNERS,
    QUINELLA_LEADS,
    QUOTE_LEADS,
    RUNNER_SLOTS,
)
from make_features.asof_history.history import BoolArray, FloatArray, IntArray
from make_features.asof_history.source import (
    QUINELLA_PAIRS,
    QuinellaQuotes,
    WinPlaceQuotes,
)

type HoldReason = Literal[
    "start_time_missing",
    "card_number_missing",
    "card_number_repeated",
    "no_quote_before_freeze",
    "conflicting_publications",
    "quote_slot_mismatch",
    "quote_number_not_on_card",
    "runner_without_votes",
    "fewer_than_five_runners",
]
_PAIR_LOW = np.array([low - 1 for low, _ in QUINELLA_PAIRS])
_PAIR_HIGH = np.array([high - 1 for _, high in QUINELLA_PAIRS])


@dataclass(frozen=True)
class RaceMarket:
    """Hold the runners of one race and their market columns.

    ``runners`` marks the given card rows; ``values`` has one float64 row per runner in
    ``contract.MARKET_COLUMNS`` order. ``quinella_odds`` holds the freeze-time odds of every
    pair of runners in ``combinations.runner_pairs`` order, NaN without a price;
    ``quinella_minute`` is -1 when no quinella was published by freeze.
    """

    runners: BoolArray
    published_minute: int
    values: FloatArray
    quinella_minute: int
    quinella_odds: FloatArray


def publication_positions(
    minutes: IntArray, start_minute: int, leads: tuple[int, ...]
) -> dict[int, int]:
    """Return the last row published at least each lead before the start, or -1."""
    return {
        lead: int(np.searchsorted(minutes, start_minute - lead, side="right")) - 1 for lead in leads
    }


def read_market(
    numbers: FloatArray, start_minute: int, win_place: WinPlaceQuotes, quinella: QuinellaQuotes
) -> RaceMarket | HoldReason:
    """Return the freeze-time market of one race, or the reason to hold it.

    ``numbers`` are the horse numbers of the complete card. Other publications may be
    present; only those that a lead selects are read or checked, so a race gives the
    same answer from its complete series and from the selected rows.
    """
    if start_minute < 0:
        return "start_time_missing"
    if not np.all((numbers >= 1) & (numbers <= RUNNER_SLOTS)):
        return "card_number_missing"
    slots = numbers.astype(np.int64) - 1
    if len(np.unique(slots)) != len(slots):
        return "card_number_repeated"
    quotes = _selected_quotes(win_place, start_minute)
    pairs = _selected_pairs(quinella, start_minute)
    if quotes is None or pairs is None:
        return "conflicting_publications"
    if not len(quotes.minute):
        return "no_quote_before_freeze"
    if not (quotes.slots_match.all() and pairs.slots_match.all()):
        return "quote_slot_mismatch"
    at = publication_positions(quotes.minute, start_minute, QUOTE_LEADS)
    frozen = quotes.win[at[FREEZE_OFFSET_MINUTES]]
    on_card = np.zeros(RUNNER_SLOTS, dtype=np.bool_)
    on_card[slots] = True
    if np.any(np.isfinite(frozen) & ~on_card):
        return "quote_number_not_on_card"
    if np.any(frozen[slots] == 0):
        return "runner_without_votes"
    runners = frozen[slots] > 0
    if np.count_nonzero(runners) < MINIMUM_RUNNERS:
        return "fewer_than_five_runners"
    columns = _market_columns(slots[runners], start_minute, quotes, pairs, at)
    values = np.stack([columns[column.name] for column in MARKET_COLUMNS], axis=1)
    quinella_minute, quinella_odds = _freeze_quinella(slots[runners], start_minute, pairs)
    return RaceMarket(
        runners,
        int(quotes.minute[at[FREEZE_OFFSET_MINUTES]]),
        values,
        quinella_minute,
        quinella_odds,
    )


def _freeze_quinella(
    slots: IntArray, start_minute: int, pairs: QuinellaQuotes
) -> tuple[int, FloatArray]:
    """Return the minute and the odds of the publication that ``m5_l2`` summarises."""
    low, high = runner_pairs(len(slots))
    leads = (FREEZE_OFFSET_MINUTES,)
    row = publication_positions(pairs.minute, start_minute, leads)[FREEZE_OFFSET_MINUTES]
    if row < 0:
        return -1, np.full(len(low), np.nan)
    # A publication lists the pairs of all horse numbers in the same order as a race's list.
    places = pair_places(RUNNER_SLOTS)[slots[low], slots[high]]
    return int(pairs.minute[row]), pairs.odds[row][places]


def _market_columns(
    slots: IntArray,
    start_minute: int,
    quotes: WinPlaceQuotes,
    pairs: QuinellaQuotes,
    at: dict[int, int],
) -> dict[str, FloatArray]:
    count = len(slots)
    missing = np.full(count, np.nan)
    columns: dict[str, FloatArray] = {}
    win_share: dict[int, FloatArray] = {}
    place_share: dict[int, FloatArray] = {}
    votes: dict[int, FloatArray] = {}
    for lead in QUOTE_LEADS:
        row = at[lead]
        win = low = high = missing
        total = np.full(3, np.nan)
        if row >= 0:
            win = np.where(quotes.win[row, slots] > 0, quotes.win[row, slots], np.nan)
            low, high = quotes.place_low[row, slots], quotes.place_high[row, slots]
            total = _positive_log(quotes.votes[row])
        win_share[lead] = _log_share(1 / win)
        place_share[lead] = _log_share(1 / np.sqrt(low * high))
        votes[lead] = total
        if lead in DETAILED_LEADS:
            columns[f"m{lead}_o"] = win
            columns[f"m{lead}_lo"] = low
            columns[f"m{lead}_hi"] = high
            columns[f"m{lead}_lq"] = win_share[lead]
            columns[f"m{lead}_lp"] = place_share[lead]
            for name, value in zip(("tw", "tp", "tb"), total, strict=True):
                columns[f"m{lead}_{name}"] = np.full(count, value)
    pair_share: dict[int, FloatArray] = {}
    pair_rows = publication_positions(pairs.minute, start_minute, QUINELLA_LEADS)
    for lead, row in pair_rows.items():
        pair_share[lead] = _quinella_share(pairs.odds[row])[slots] if row >= 0 else missing
        pool = _positive_log(pairs.votes[row : row + 1])[0] if row >= 0 else np.nan
        columns[f"m{lead}_l2"] = pair_share[lead]
        columns[f"m{lead}_tq"] = np.full(count, pool)
    now = win_share[FREEZE_OFFSET_MINUTES]
    place_now = place_share[FREEZE_OFFSET_MINUTES]
    pair_now = pair_share[FREEZE_OFFSET_MINUTES]
    for lead in QUOTE_LEADS[1:]:
        columns[f"mv_m{lead}"] = now - win_share[lead]
    for lead in (30, 120):
        columns[f"pmv_{lead}"] = place_now - place_share[lead]
        columns[f"qmv_{lead}"] = pair_now - pair_share[lead]
    age = start_minute - int(quotes.minute[at[FREEZE_OFFSET_MINUTES]])
    ahead = (now[None, :] > now[:, None]).sum(axis=1)
    level = (now[None, :] == now[:, None]).sum(axis=1)
    columns.update(
        p_vs_w=place_now - now,
        q_vs_w=pair_now - now,
        pw=columns["m5_hi"] / columns["m5_lo"],
        gr_w=np.full(count, votes[5][0] - votes[30][0]),
        gr_w10=np.full(count, votes[5][0] - votes[10][0]),
        m5_lead=np.full(count, float(age)),
        m5_rank=ahead + (level + 1) / 2,
        fav_lq=np.full(count, now.max()),
        ent=np.full(count, -(np.exp(now) * now).sum()),
    )
    return columns


def _selected_quotes(quotes: WinPlaceQuotes, start_minute: int) -> WinPlaceQuotes | None:
    """Keep one row for each selected minute; None when equal minutes disagree."""
    rows = _selected_rows(quotes.minute, start_minute, QUOTE_LEADS)
    kept = _distinct_minutes(
        quotes.minute[rows],
        np.concatenate(
            (
                quotes.win[rows],
                quotes.place_low[rows],
                quotes.place_high[rows],
                quotes.votes[rows],
                quotes.slots_match[rows, None],
            ),
            axis=1,
        ),
    )
    if kept is None:
        return None
    rows = rows[kept]
    return WinPlaceQuotes(
        quotes.race_id[rows],
        quotes.minute[rows],
        quotes.win[rows],
        quotes.place_low[rows],
        quotes.place_high[rows],
        quotes.votes[rows],
        quotes.slots_match[rows],
    )


def _selected_pairs(quotes: QuinellaQuotes, start_minute: int) -> QuinellaQuotes | None:
    rows = _selected_rows(quotes.minute, start_minute, QUINELLA_LEADS)
    kept = _distinct_minutes(
        quotes.minute[rows],
        np.concatenate(
            (quotes.odds[rows], quotes.votes[rows, None], quotes.slots_match[rows, None]), axis=1
        ),
    )
    if kept is None:
        return None
    rows = rows[kept]
    return QuinellaQuotes(
        quotes.race_id[rows],
        quotes.minute[rows],
        quotes.odds[rows],
        quotes.votes[rows],
        quotes.slots_match[rows],
    )


def _selected_rows(minutes: IntArray, start_minute: int, leads: tuple[int, ...]) -> IntArray:
    """Return every row published in a minute that some lead selects."""
    positions = publication_positions(minutes, start_minute, leads).values()
    chosen = [int(minutes[position]) for position in positions if position >= 0]
    return np.flatnonzero(np.isin(minutes, chosen))


def _distinct_minutes(minutes: IntArray, values: FloatArray) -> IntArray | None:
    repeated = np.flatnonzero(minutes[1:] == minutes[:-1]) + 1
    if len(repeated) and not np.array_equal(values[repeated], values[repeated - 1], equal_nan=True):
        return None
    return np.setdiff1d(np.arange(len(minutes)), repeated)


def _log_share(strength: FloatArray) -> FloatArray:
    """Return the log share of each runner; a runner without a price is missing."""
    total = np.nansum(strength)
    if not total > 0:
        return np.full(len(strength), np.nan)
    return np.asarray(np.log(strength / total), dtype=np.float64)


def _quinella_share(odds: FloatArray) -> FloatArray:
    """Return the log of half the share of all pairs that contain each horse number."""
    strength = np.nan_to_num(1 / odds)
    result = np.full(RUNNER_SLOTS, np.nan)
    total = strength.sum()
    if total > 0:
        share = np.bincount(_PAIR_LOW, strength, RUNNER_SLOTS)
        share += np.bincount(_PAIR_HIGH, strength, RUNNER_SLOTS)
        held = share > 0
        result[held] = np.log(share[held] / total / 2)
    return result


def _positive_log(values: FloatArray) -> FloatArray:
    return np.log(np.where(values > 0, values, np.nan))
