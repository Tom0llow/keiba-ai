"""Own the fixed rules, constants and ordered columns of the as-of history features.

Nothing here is configurable. A change that alters any value or meaning must raise
``RULE_VERSION``; the persisted contract hash covers every constant and column below.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date
from typing import Literal

RULE_VERSION = "asof_history_v1"

# Time rules. A result is usable from the race date + RESULT_DELAY_DAYS + 1 (ADR-030).
RESULT_DELAY_DAYS = 7
FREEZE_OFFSET_MINUTES = 5
HISTORY_FIRST_YEAR = 1998
FIRST_TARGET_DATE = date(2005, 1, 1)
MINIMUM_RUNNERS = 5

# Par times use the four previous years; the last one ends where every result is usable
# before the first meeting of the target year.
PAR_YEARS = 4
PAR_LAST_MONTH = 12
PAR_LAST_DAY = 27
PAR_EARLY_YEARS = (1998, 1999)
PAR_FASTEST_RUNNERS = 3
PAR_GOING_LIMIT = 1.0
VARIANT_PRIOR_RACES = 2.0
# Curves from the final market to outcomes are fitted before the first target year.
CURVE_LAST_YEAR = 2004
CURVE_BINS = 40
MARGIN_CAP = 4.0

# Which races and starts count. Codes follow JV-Data 4.9.0.1.
CENTRAL_VENUES = tuple(f"{venue:02d}" for venue in range(1, 11))
WESTERN_VENUES = (7, 8, 9, 10)
FINAL_STATUS = "7"
WITHDRAWN_STATUSES = ("0", "9")
INTERMEDIATE_STATUS = "1"
NEVER_STARTED_CODES = (1.0, 2.0, 3.0)
FINISHED_CODES = (0.0, 7.0)
PLACED_POSITIONS = 3
RUNNER_SLOTS = 18
TURF_TRACKS = (10, 22)
DIRT_TRACKS = (23, 29)
JUMP_TRACKS = (51, 59)
STRAIGHT_TRACKS = (10, 29)
LEFT_TRACKS = (11, 12, 13, 14, 15, 16, 23, 25, 27)
RIGHT_TRACKS = (17, 18, 19, 20, 21, 22, 24, 26, 28)
LAST_3F_RANGE = (25.0, 70.0)

# Class levels: the grade first, then the condition code; younger races count lower.
GRADE_LEVELS = (("A", 8.0), ("B", 7.0), ("C", 6.0))
LISTED_GRADES = ("D", "E", "L", "F", "G", "H")
LISTED_LEVEL = 5.5
OPEN_CONDITION = 999
CONDITION_LEVELS = (
    (999, 5.0),
    (16, 4.0),
    (1600, 4.0),
    (10, 3.0),
    (1000, 3.0),
    (5, 2.0),
    (500, 2.0),
    (701, 1.0),
    (702, 1.0),
    (703, 1.0),
)
DEFAULT_CLASS_LEVEL = 2.0
YOUNG_RACE_OFFSETS = ((11, -0.6), (12, -0.2))

DISTANCE_BAND_EDGES = (0.0, 1200.0, 1400.0, 1600.0, 1800.0, 2200.0, 9999.0)
REST_BAND_EDGES = (15.0, 29.0, 71.0, 181.0, 9000.0)
REST_WITHOUT_START = 9999.0
POSITION_BAND_EDGES = (-9.0, -0.12, 0.0, 0.12, 9.0)
FRONT_THRESHOLD = -0.15
GATE_GROUPS = 4
DAYS_PER_MONTH = 30.44
RATING_MINIMUM_RUNNERS = 3
RATING_VARIANCE_FLOOR = 1e-5
RATING_STAFF_DRIFT = 0.004
RATING_SIRE_DRIFT = 0.0002
RECENT_FIGURES = 5
SPREAD_FIGURES = 6
FIGURE_SPREAD_MINIMUM = 3

type Stage = Literal["base", "field", "market"]
type Population = Literal["own", "card", "priced", "published"]


@dataclass(frozen=True)
class AsofColumn:
    """Describe one persisted feature: when it is known and whom it compares."""

    name: str
    stage: Stage
    population: Population
    group: str
    unit: str
    meaning: str


@dataclass(frozen=True)
class RatingSpec:
    """Fix one sequential rating: its score, surface and variances."""

    tag: str
    score: str
    surface: Literal["flat", "turf", "dirt"]
    noise: float
    horse_variance: float
    daily_drift: float
    jockey_variance: float
    trainer_variance: float
    sire_variance: float
    meaning: str


@dataclass(frozen=True)
class WindowSpec:
    """Fix one shrunken mean over past starts that share a key."""

    tag: str
    keys: tuple[str, ...]
    values: tuple[str, ...]
    days: int
    prior: float
    meaning: str


@dataclass(frozen=True)
class WorkoutSpec:
    """Fix one workout table and the two times read from it."""

    tag: str
    table: str
    total_column: str
    last_column: str
    meaning: str


RATINGS = (
    RatingSpec("perf", "perf", "flat", 0.55, 0.6, 0.0006, 0.02, 0.02, 0.05, "margin"),
    RatingSpec("turf", "perf", "turf", 0.55, 0.6, 0.0006, 0.02, 0.02, 0.05, "margin on turf"),
    RatingSpec("dirt", "perf", "dirt", 0.65, 0.7, 0.0006, 0.02, 0.02, 0.05, "margin on dirt"),
    RatingSpec("rank", "finish_logit", "flat", 1.6, 1.0, 0.0008, 0.05, 0.05, 0.08, "finish"),
    RatingSpec("mkt", "lfq_rel", "flat", 0.35, 1.0, 0.0010, 0.05, 0.03, 0.1, "final market share"),
    RatingSpec("early", "forward", "flat", 0.05, 0.05, 0.00004, 0.004, 0.002, 0.006, "forwardness"),
    RatingSpec("l3", "l3rel", "flat", 0.45, 0.4, 0.0005, 0.02, 0.02, 0.04, "last 600 m"),
    RatingSpec("pfres", "pfres", "flat", 0.6, 0.1, 0.0002, 0.01, 0.01, 0.01, "market residual"),
)
RATING_PARTS = (
    ("", "sequential rating"),
    ("_var", "variance of the sequential rating"),
    ("_j", "jockey effect in the sequential rating"),
    ("_t", "trainer effect in the sequential rating"),
)

LAG_MEANINGS = {
    "fig": "speed figure",
    "perf": "minus margin per 1000 m, capped",
    "frank": "relative finish",
    "lfq": "log share of the final win market",
    "l3rel": "last 600 m against the field",
    "early": "first recorded corner position",
    "cls": "class level",
    "pfres": "margin residual given the final market",
}
RECENT_LAGS = tuple(LAG_MEANINGS)
OLDER_LAGS = ("fig", "perf", "lfq")

_RESIDUALS = ("wres", "pres", "pfres")
_RATES = (*_RESIDUALS, "win", "plc")
_PEDIGREE = ("perf", *_RESIDUALS)
VALUE_MEANINGS = {
    "wres": "win minus the win rate implied by the final odds",
    "pres": "top-3 minus the top-3 rate implied by the final odds",
    "pfres": "margin residual given the final market",
    "win": "win",
    "plc": "top-3 finish",
    "perf": "minus margin per 1000 m, capped",
    "perf_rel": "minus margin per 1000 m against the field",
    "fig": "speed figure",
}
WINDOWS = (
    WindowSpec("jk365", ("jockey",), _RATES, 365, 50, "jockey"),
    WindowSpec("jk60", ("jockey",), _RESIDUALS, 60, 30, "jockey"),
    WindowSpec("tr365", ("trainer",), _RATES, 365, 50, "trainer"),
    WindowSpec("tr60", ("trainer",), _RESIDUALS, 60, 20, "trainer"),
    WindowSpec("jt", ("jockey", "trainer"), _RESIDUALS, 1095, 15, "jockey and trainer"),
    WindowSpec(
        "jkc", ("jockey", "venue", "surface"), _RESIDUALS, 1095, 40, "jockey, venue, surface"
    ),
    WindowSpec(
        "jkd",
        ("jockey", "distance_band", "surface"),
        _RESIDUALS,
        1095,
        40,
        "jockey, distance band, surface",
    ),
    WindowSpec(
        "trc", ("trainer", "venue", "surface"), _RESIDUALS, 1095, 30, "trainer, venue, surface"
    ),
    WindowSpec("own", ("owner",), _RESIDUALS, 1095, 40, "owner"),
    WindowSpec("brd", ("breeder",), _RESIDUALS, 1095, 40, "breeder"),
    WindowSpec("si_s", ("sire", "surface"), _PEDIGREE, 1460, 40, "sire, surface"),
    WindowSpec(
        "si_sd",
        ("sire", "surface", "distance_band"),
        _PEDIGREE,
        1460,
        40,
        "sire, surface, distance band",
    ),
    WindowSpec("si_c", ("sire", "course"), _PEDIGREE, 1460, 30, "sire, course configuration"),
    WindowSpec("ds_s", ("dam_sire", "surface"), _PEDIGREE, 1460, 60, "dam sire, surface"),
    WindowSpec(
        "ds_sd",
        ("dam_sire", "surface", "distance_band"),
        _PEDIGREE,
        1460,
        60,
        "dam sire, surface, distance band",
    ),
    WindowSpec("dam", ("dam",), _PEDIGREE, 3650, 5, "dam"),
    WindowSpec("h_s", ("horse", "surface"), ("perf", "fig", "pres"), 3650, 1, "horse, surface"),
    WindowSpec(
        "h_sd",
        ("horse", "surface", "distance_band"),
        ("perf", "fig", "pres"),
        3650,
        1,
        "horse, surface, distance band",
    ),
    WindowSpec(
        "h_c", ("horse", "venue", "surface"), ("perf", "pres"), 3650, 1, "horse, venue, surface"
    ),
    WindowSpec("h_j", ("horse", "jockey"), ("perf", "pres"), 3650, 1, "horse, jockey"),
    WindowSpec(
        "h_t", ("horse", "turn", "surface"), ("perf", "pres"), 3650, 1, "horse, turn, surface"
    ),
    WindowSpec("h_all", ("horse",), ("pres", "wres", "pfres", "plc", "win"), 3650, 3, "horse"),
    WindowSpec("h180", ("horse",), ("perf", "fig", "plc"), 180, 1, "horse"),
    WindowSpec("trr", ("trainer", "rest_band"), _RESIDUALS, 1460, 30, "trainer, rest band"),
    WindowSpec("trf", ("trainer", "first_start"), _RESIDUALS, 1460, 30, "trainer, first start"),
    WindowSpec(
        "gt_c",
        ("course", "gate_quarter"),
        ("perf_rel", *_RESIDUALS),
        1460,
        100,
        "course configuration, gate quarter",
    ),
    WindowSpec(
        "gt_cc",
        ("course", "rail", "gate_quarter"),
        ("pfres", "pres"),
        1460,
        60,
        "course configuration, rail setting, gate quarter",
    ),
    WindowSpec(
        "st_c",
        ("course", "position_band"),
        ("pfres", "pres"),
        1460,
        100,
        "course configuration, expected position band",
    ),
)
# These windows describe the gate or position, which depend on the whole card.
_CARD_WINDOWS = frozenset({"gt_c", "gt_cc", "st_c"})

WORKOUTS = (
    WorkoutSpec("hc", "NL_HC_HANRO", "HaronTime4", "LapTime1", "hill"),
    WorkoutSpec("wc", "NL_WC_WOOD", "HaronTime5", "LapTime1", "wood"),
)
WORKOUT_WINDOWS = (("w1", 8), ("w4", 29), ("yr", 366))
WORKOUT_BEST_DAYS = 15
WORKOUT_BEST_SESSIONS = 8
WORKOUT_TOTAL_RANGE = (30.0, 120.0)
WORKOUT_LAST_RANGE = (9.0, 25.0)

QUOTE_LEADS = (5, 10, 20, 30, 60, 120, 240)
QUINELLA_LEADS = (5, 30, 120)
DETAILED_LEADS = (5, 30, 60, 120)

_LAG_CHANGES = (
    ("d_dist", "metres", "distance change from the last start"),
    ("d_futan", "kilograms", "card weight change from the last start"),
    ("d_surf", "code", "surface code change from the last start"),
    ("same_jockey", "flag", "the card jockey rode the last start"),
    ("same_trainer", "flag", "the trainer is that of the last start"),
    ("d_blinker", "code", "blinker change from the last start"),
    ("p_fn", "horses", "card size of the last start"),
    ("p_ijyo", "code", "abnormal code of the last start"),
    ("d_cls", "level", "class change from the last start"),
    ("c4gain_l1", "ratio", "corner 4 position minus relative finish in the last start"),
    ("fig_max5", "seconds per 1000 m", "best speed figure of the last 5 starts"),
    ("fig_mean5", "seconds per 1000 m", "mean speed figure of the last 5 starts"),
    ("fig_std5", "seconds per 1000 m", "spread of the speed figures of the last 6 starts"),
)
_CARD_COLUMNS: tuple[tuple[str, Population, str, str], ...] = (
    ("uma", "own", "number", "horse number"),
    ("waku", "own", "number", "bracket number"),
    ("sex", "own", "code", "sex code"),
    ("age", "own", "years", "age"),
    ("futan", "own", "kilograms", "carried weight on the card"),
    ("blinker", "own", "code", "blinker code"),
    ("minarai", "own", "code", "apprentice code on the card"),
    ("dist", "own", "metres", "race distance"),
    ("track", "own", "code", "track code"),
    ("surf", "own", "code", "surface: 0 turf, 1 dirt"),
    ("cls", "own", "level", "class level: 1 maiden to 8 grade 1"),
    ("syubetu", "own", "code", "race age category"),
    ("jyuryo", "own", "code", "weight rule"),
    ("turn", "own", "code", "turn: 0 straight, 1 left, 2 right"),
    ("kaiji", "own", "number", "meeting number"),
    ("nichiji", "own", "number", "day of the meeting"),
    ("rno", "own", "number", "race number"),
    ("fn", "card", "horses", "horses on the card, scratched ones included"),
    ("agem", "own", "months", "age in months"),
    ("prize", "own", "100 yen", "first prize before any change"),
    ("tozai", "own", "code", "trainer region"),
    ("jyo", "own", "code", "venue"),
    ("ug", "card", "ratio", "relative gate on the card"),
    ("month", "own", "month", "calendar month"),
    ("tozai_away", "own", "flag", "the trainer region differs from the venue region"),
    ("early_rel", "card", "ratio", "expected early position against the card; low is forward"),
)
# Columns that also enter the model relative to the priced runners.
_RELATIVE_PREFIXES = (
    "kal_",
    "fig_",
    "perf_l",
    "lfq_",
    "l3rel_",
    "jk365",
    "tr365",
    "jt_",
    "jkc_",
    "jkd_",
    "trc_",
    "si_",
    "ds_s_",
    "h_",
    "h180",
    "dam_",
    "own_",
    "brd_",
    "hc_b14",
    "hc_dyr",
    "hc_w1",
    "wc_b14",
    "wc_dyr",
)
_RELATIVE_EXTRAS = (
    "futan",
    "agem",
    "rest",
    "nstart",
    "cls_l1",
    "frank_l1",
    "pfres_l1",
    "trr_pres",
    "gt_c_pfres",
    "st_c_pfres",
)
AGAINST_BEST = ("kal_perf", "kal_surf", "kal_rank", "kal_mkt", "fig_max5", "kal_mkt_j")


def value_suffix(value: str) -> str:
    """Return the persisted suffix of one windowed value."""
    return "perf" if value == "perf_rel" else value


def _base_columns() -> tuple[AsofColumn, ...]:
    columns: list[AsofColumn] = []

    def add(name: str, group: str, unit: str, meaning: str, population: Population = "own") -> None:
        columns.append(AsofColumn(name, "base", population, group, unit, meaning))

    for rating in RATINGS:
        for suffix, part in RATING_PARTS:
            add(f"kal_{rating.tag}{suffix}", "rating", "score", f"{part} of {rating.meaning}")
    add("kal_surf", "rating", "score", "margin rating on the surface of the race")
    add("kal_surf_var", "rating", "score", "variance of the margin rating on that surface")
    add("nstart", "lag", "starts", "visible past starts")
    add("rest", "lag", "days", "days since the last visible start")
    for lag in range(1, 6):
        for name in RECENT_LAGS if lag <= 3 else OLDER_LAGS:
            add(f"{name}_l{lag}", "lag", "score", f"{LAG_MEANINGS[name]}, {lag} starts back")
    for name, unit, meaning in _LAG_CHANGES:
        add(name, "lag", unit, meaning)
    for window in WINDOWS:
        population: Population = "card" if window.tag in _CARD_WINDOWS else "own"
        scope = f"by {window.meaning} over {window.days} days"
        for position, value in enumerate(window.values):
            meaning = f"shrunken mean of {VALUE_MEANINGS[value]} {scope}"
            add(f"{window.tag}_{value_suffix(value)}", "window", "score", meaning, population)
            if position == 0:
                add(f"{window.tag}_n", "window", "starts", f"values {scope}", population)
    for workout in WORKOUTS:
        for tag, days in WORKOUT_WINDOWS:
            scope = f"of {workout.meaning} workouts in the last {days} days"
            add(f"{workout.tag}_{tag}_n", "workout", "sessions", f"count {scope}")
            add(f"{workout.tag}_{tag}_t", "workout", "seconds", f"mean total time {scope}")
            add(f"{workout.tag}_{tag}_l", "workout", "seconds", f"mean last 200 m {scope}")
        best = f"best {workout.meaning} workout in the last {WORKOUT_BEST_DAYS} days"
        add(f"{workout.tag}_b14_t", "workout", "seconds", f"{best}, total time")
        add(f"{workout.tag}_b14_l", "workout", "seconds", f"{best}, last 200 m")
        add(f"{workout.tag}_dyr_t", "workout", "seconds", f"{best} minus the year mean, total time")
        add(f"{workout.tag}_dyr_l", "workout", "seconds", f"{best} minus the year mean, last 200 m")
    for name, population, unit, meaning in _CARD_COLUMNS:
        add(name, "card", unit, meaning, population)
    return tuple(columns)


def _is_relative(name: str) -> bool:
    return name.startswith(_RELATIVE_PREFIXES) and not name.endswith(("_n", "_var"))


def _field_columns(base: tuple[AsofColumn, ...]) -> tuple[AsofColumn, ...]:
    by_name = {column.name: column for column in base}
    relative = [column.name for column in base if _is_relative(column.name)]
    relative.extend(_RELATIVE_EXTRAS)

    def field(name: str, unit: str, meaning: str) -> AsofColumn:
        return AsofColumn(name, "field", "priced", "relative", unit, meaning)

    return (
        field("fn_now", "horses", "runners priced at freeze"),
        *(
            field(f"{name}~", by_name[name].unit, f"{by_name[name].meaning}, minus the runner mean")
            for name in relative
        ),
        *(
            field(f"{name}^", by_name[name].unit, f"{by_name[name].meaning}, minus the best runner")
            for name in AGAINST_BEST
        ),
        field("nfront", "horses", "runners expected to race in front"),
    )


def _market_columns() -> tuple[AsofColumn, ...]:
    columns: list[AsofColumn] = []

    def add(name: str, population: Population, unit: str, meaning: str) -> None:
        columns.append(AsofColumn(name, "market", population, "market", unit, meaning))

    for lead in DETAILED_LEADS:
        when = f"{lead} minutes before the start"
        add(f"m{lead}_o", "published", "odds", f"win odds {when}")
        add(f"m{lead}_lo", "published", "odds", f"lowest place odds {when}")
        add(f"m{lead}_hi", "published", "odds", f"highest place odds {when}")
        add(f"m{lead}_lq", "priced", "log share", f"win market share {when}")
        add(f"m{lead}_lp", "priced", "log share", f"place market share {when}")
        add(f"m{lead}_tw", "published", "log votes", f"win votes {when}")
        add(f"m{lead}_tp", "published", "log votes", f"place votes {when}")
        add(f"m{lead}_tb", "published", "log votes", f"bracket quinella votes {when}")
    for lead in QUINELLA_LEADS:
        when = f"{lead} minutes before the start"
        add(f"m{lead}_l2", "published", "log share", f"share in the quinella market {when}")
        add(f"m{lead}_tq", "published", "log votes", f"quinella votes {when}")
    for lead in QUOTE_LEADS[1:]:
        add(f"mv_m{lead}", "priced", "log ratio", f"win share change since {lead} minutes")
    for lead in (30, 120):
        add(f"pmv_{lead}", "priced", "log ratio", f"place share change since {lead} minutes")
    for lead in (30, 120):
        add(f"qmv_{lead}", "published", "log ratio", f"quinella share change since {lead} minutes")
    add("p_vs_w", "priced", "log ratio", "place share against win share")
    add("q_vs_w", "priced", "log ratio", "quinella share against win share")
    add("pw", "published", "ratio", "highest over lowest place odds")
    add("gr_w", "published", "log ratio", "win vote growth since 30 minutes")
    add("gr_w10", "published", "log ratio", "win vote growth since 10 minutes")
    add("m5_lead", "published", "minutes", "age of the last publication before freeze")
    add("m5_rank", "priced", "rank", "rank in the win market")
    add("fav_lq", "priced", "log share", "win market share of the favourite")
    add("ent", "priced", "nats", "entropy of the win market")
    return tuple(columns)


BASE_COLUMNS = _base_columns()
FIELD_COLUMNS = _field_columns(BASE_COLUMNS)
MARKET_COLUMNS = _market_columns()
ASOF_COLUMNS = (*BASE_COLUMNS, *FIELD_COLUMNS, *MARKET_COLUMNS)
RELATIVE_NAMES = tuple(c.name[:-1] for c in FIELD_COLUMNS if c.name.endswith("~"))


def contract_metadata() -> dict[str, object]:
    """Return every rule that defines the values, as JSON-compatible data."""
    constants = {
        name: value.isoformat() if isinstance(value, date) else value
        for name, value in sorted(globals().items())
        if name.isupper() and not name.startswith("_") and name not in _STRUCTURED
    }
    return {
        "rule_version": RULE_VERSION,
        "constants": constants,
        "ratings": [asdict(rating) for rating in RATINGS],
        "windows": [asdict(window) for window in WINDOWS],
        "workouts": [asdict(workout) for workout in WORKOUTS],
        "columns": [asdict(column) for column in ASOF_COLUMNS],
    }


_STRUCTURED = frozenset(
    {
        "RULE_VERSION",
        "RATINGS",
        "WINDOWS",
        "WORKOUTS",
        "BASE_COLUMNS",
        "FIELD_COLUMNS",
        "MARKET_COLUMNS",
        "ASOF_COLUMNS",
        "RELATIVE_NAMES",
    }
)


def contract_sha256() -> str:
    """Hash the complete contract in canonical JSON."""
    payload = json.dumps(
        contract_metadata(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode()).hexdigest()
