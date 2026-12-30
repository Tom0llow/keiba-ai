"""Convert declarative acquisition profiles into validated settings."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date, datetime
from pathlib import Path
from typing import Any

from configuration.loader import load_toml
from configuration.path_resolver import resolve_path
from domain.race_key import RaceKey
from jra_van_retriever.config.validation import (
    _optional_date,
    _optional_datetime,
    _optional_datetimes,
    _require_bool,
    _require_date,
    _require_positive_int,
    _require_positive_int_tuple,
    _require_string,
    _require_string_set,
    _require_table,
    validate_race_day_odds_profile,
    validate_race_day_prediction_profile,
)


@dataclass(frozen=True)
class JVLinkProfile:
    """Declarative enablement policy for one JVLinkToSQLite execution mode."""

    normal_update: bool
    setup_update: bool
    realtime_update: bool
    normal_data_specs: frozenset[str]
    setup_data_specs: frozenset[str]
    realtime_data_specs: frozenset[str]
    start_datetime: datetime | None = None
    race_start_date: date | None = None
    start_datetimes: dict[str, datetime] | None = None
    normal_start_floors: dict[str, datetime] | None = None
    skip_existing: bool = False


@dataclass(frozen=True)
class RaceDayOddsProfile(JVLinkProfile):
    """Realtime capture profile with its planned offsets and lateness limit."""

    offsets_minutes: tuple[int, ...] = (30, 10, 5, 2)
    late_tolerance_seconds: int = 60
    execution_timeout_seconds: int = 30
    tc_check_timeout_seconds: int = 20
    tc_check_lead_seconds: int = 40
    # Minutes before the start of the 0B41/0B42 prediction fetch (ADR-032 Amendment 2).
    prediction_offset_minutes: int | None = None


@dataclass(frozen=True)
class RaceDayAutomationProfile:
    """Limits of the automatic race-day run and the location of its notice address."""

    refresh_timeout_seconds: int
    agent_wait_seconds: int
    # One wait per consecutive stop without data; the run gives up at the next stop.
    retry_wait_seconds: tuple[int, ...]
    webhook_url_file: Path


@dataclass(frozen=True)
class ProfitReportProfile:
    """Files of the daily profit notice (ADR-066): the ledger and its own notice address."""

    purchase_ledger: Path
    webhook_url_file: Path

    @classmethod
    def from_toml(cls, config_path: Path) -> ProfitReportProfile | None:
        """Load ``[profit_report]`` of the JVLink configuration, or None without the section.

        ``JVLinkConfig`` does not read it, so a mistake in it never stops a retrieval.
        """
        name = "profit_report"
        resolved = config_path.expanduser().resolve()
        config = load_toml(resolved)
        if config.get(name) is None:
            return None
        section = _require_table(config, name)
        if section.keys() - {field.name for field in fields(cls)}:
            raise ValueError(f"[{name}] contains unsupported settings")
        return cls(
            **{
                field.name: resolve_path(
                    resolved, section.get(field.name), field=f"[{name}].{field.name}"
                )
                for field in fields(cls)
            }
        )


@dataclass(frozen=True)
class HistoricalOddsBatch:
    """Fixed year range for weekly historical odds retrieval."""

    first_year: int
    last_year: int
    years_per_run: int

    def __post_init__(self) -> None:
        if any(
            type(value) is not int
            for value in (self.first_year, self.last_year, self.years_per_run)
        ):
            raise ValueError("historical_odds.batch years must be integers")
        if not 1000 <= self.first_year <= self.last_year <= 9998:
            raise ValueError("historical_odds.batch year range is invalid")
        if self.years_per_run != 1:
            raise ValueError("historical_odds.batch.years_per_run must be 1")


@dataclass(frozen=True)
class JVLinkConfig:
    """Local JVLinkToSQLite paths, retrieval profiles, and target race."""

    executable: Path
    seed_setting: Path
    historical: JVLinkProfile
    historical_odds: JVLinkProfile
    latest: JVLinkProfile
    realtime_history: JVLinkProfile
    realtime_current: JVLinkProfile
    realtime_race: RaceKey | None = None
    historical_odds_batch: HistoricalOddsBatch | None = None
    race_day_odds: RaceDayOddsProfile | None = None
    race_day_automation: RaceDayAutomationProfile | None = None

    @classmethod
    def from_toml(cls, config_path: Path) -> JVLinkConfig:
        """Load and validate the JVLink configuration."""
        resolved = config_path.expanduser().resolve()
        config = load_toml(resolved)

        jvlink = _require_table(config, "jvlink")
        loaded = cls(
            executable=resolve_path(
                resolved, jvlink.get("executable"), field="[jvlink].executable"
            ),
            seed_setting=resolve_path(
                resolved, jvlink.get("seed_setting"), field="[jvlink].seed_setting"
            ),
            historical=_load_profile(config, "historical"),
            historical_odds=_load_profile(config, "historical_odds"),
            latest=_load_profile(config, "latest"),
            realtime_history=_load_profile(config, "realtime_history"),
            realtime_current=_load_profile(config, "realtime_current"),
            realtime_race=_optional_race_key(config, "realtime"),
            historical_odds_batch=_load_batch(config),
            race_day_odds=_load_race_day_odds(config),
            race_day_automation=_load_race_day_automation(resolved, config),
        )
        if loaded.race_day_automation is not None and loaded.race_day_odds is None:
            raise ValueError("[race_day_automation] requires [race_day_odds]")
        if (
            loaded.race_day_odds is not None
            and loaded.race_day_odds.prediction_offset_minutes is not None
        ):
            # The prediction fetch runs the realtime-history profile (0B41/0B42 only).
            validate_race_day_prediction_profile(loaded.realtime_history)
        return loaded


def _load_batch(config: dict[str, Any]) -> HistoricalOddsBatch | None:
    odds = _require_table(config, "historical_odds")
    if "batch" not in odds:
        return None
    section = _require_table(odds, "batch")
    allowed = {"first_year", "last_year", "years_per_run"}
    if section.keys() - allowed:
        raise ValueError("historical_odds.batch contains unsupported settings")
    years: list[int] = []
    for key in ("first_year", "last_year", "years_per_run"):
        value = section.get(key)
        if type(value) is not int:
            raise ValueError(f"historical_odds.batch.{key} must be an integer")
        years.append(value)
    return HistoricalOddsBatch(years[0], years[1], years[2])


def _load_profile(config: dict[str, Any], name: str) -> JVLinkProfile:
    section = _require_table(config, name)
    normal_update = _require_bool(section, "normal_update", name)
    normal_data_specs = _require_string_set(section, "normal_data_specs", name)
    setup_data_specs = _require_string_set(section, "setup_data_specs", name)
    start_datetime = _optional_datetime(section, "start_datetime", name)
    start_datetimes = _optional_datetimes(section, "start_datetimes", name)
    normal_start_floors: dict[str, datetime] | None = None
    if "normal_start_floors" in section:
        if name != "latest":
            raise ValueError("normal_start_floors is supported only by [latest]")
        if not normal_update:
            raise ValueError("[latest].normal_start_floors requires normal_update=true")
        normal_start_floors = _optional_datetimes(
            section, "normal_start_floors", name, require_local=True
        )
        if not set(normal_start_floors) <= set(normal_data_specs):
            raise ValueError("[latest].normal_start_floors must contain only normal_data_specs")
    if start_datetime is not None and start_datetimes:
        raise ValueError(f"[{name}] must define only one of start_datetime or start_datetimes")
    if start_datetimes and set(start_datetimes) != set(setup_data_specs):
        raise ValueError(f"[{name}].start_datetimes must contain exactly the setup_data_specs")
    return JVLinkProfile(
        normal_update=normal_update,
        setup_update=_require_bool(section, "setup_update", name),
        realtime_update=_require_bool(section, "realtime_update", name),
        normal_data_specs=normal_data_specs,
        setup_data_specs=setup_data_specs,
        realtime_data_specs=_require_string_set(section, "realtime_data_specs", name),
        start_datetime=start_datetime,
        start_datetimes=start_datetimes or None,
        normal_start_floors=normal_start_floors,
        race_start_date=_optional_date(section, "race_start_date", name),
        skip_existing=(
            _require_bool(section, "skip_existing", name) if "skip_existing" in section else False
        ),
    )


def _load_race_day_odds(config: dict[str, Any]) -> RaceDayOddsProfile | None:
    if config.get("race_day_odds") is None:
        return None
    section = _require_table(config, "race_day_odds")
    base = _load_profile(config, "race_day_odds")
    profile = RaceDayOddsProfile(
        normal_update=base.normal_update,
        setup_update=base.setup_update,
        realtime_update=base.realtime_update,
        normal_data_specs=base.normal_data_specs,
        setup_data_specs=base.setup_data_specs,
        realtime_data_specs=base.realtime_data_specs,
        start_datetime=base.start_datetime,
        race_start_date=base.race_start_date,
        start_datetimes=base.start_datetimes,
        skip_existing=base.skip_existing,
        offsets_minutes=_require_positive_int_tuple(section, "offsets_minutes", "race_day_odds"),
        late_tolerance_seconds=_require_positive_int(
            section, "late_tolerance_seconds", "race_day_odds"
        ),
        execution_timeout_seconds=_require_positive_int(
            section, "execution_timeout_seconds", "race_day_odds"
        ),
        tc_check_timeout_seconds=_require_positive_int(
            section, "tc_check_timeout_seconds", "race_day_odds"
        ),
        tc_check_lead_seconds=_require_positive_int(
            section, "tc_check_lead_seconds", "race_day_odds"
        ),
        prediction_offset_minutes=(
            _require_positive_int(section, "prediction_offset_minutes", "race_day_odds")
            if "prediction_offset_minutes" in section
            else None
        ),
    )
    validate_race_day_odds_profile(profile)
    return profile


def _load_race_day_automation(
    config_path: Path, config: dict[str, Any]
) -> RaceDayAutomationProfile | None:
    name = "race_day_automation"
    if config.get(name) is None:
        return None
    section = _require_table(config, name)
    if section.keys() - {field.name for field in fields(RaceDayAutomationProfile)}:
        raise ValueError(f"[{name}] contains unsupported settings")
    return RaceDayAutomationProfile(
        refresh_timeout_seconds=_require_positive_int(section, "refresh_timeout_seconds", name),
        agent_wait_seconds=_require_positive_int(section, "agent_wait_seconds", name),
        retry_wait_seconds=_require_positive_int_tuple(
            section, "retry_wait_seconds", name, unique=False
        ),
        webhook_url_file=resolve_path(
            config_path, section.get("webhook_url_file"), field=f"[{name}].webhook_url_file"
        ),
    )


def race_day_tc_profile() -> JVLinkProfile:
    """Return the fixed 0B14-only profile used before race-day time points."""
    return _realtime_profile("0B14")


def race_day_payout_profile() -> JVLinkProfile:
    """Return the fixed 0B12-only profile for a date's provisional payouts (ADR-066)."""
    return _realtime_profile("0B12")


def _realtime_profile(data_spec: str) -> JVLinkProfile:
    return JVLinkProfile(
        normal_update=False,
        setup_update=False,
        realtime_update=True,
        normal_data_specs=frozenset(),
        setup_data_specs=frozenset(),
        realtime_data_specs=frozenset({data_spec}),
    )


def _optional_race_key(config: dict[str, Any], section_name: str) -> RaceKey | None:
    value = config.get(section_name)
    if value is None:
        return None
    section = _require_table(config, section_name)
    return RaceKey(
        _require_date(section, "date", section_name),
        _require_string(section, "jyo", section_name),
        _require_string(section, "kaiji", section_name),
        _require_string(section, "nichiji", section_name),
        _require_string(section, "race", section_name),
    )
