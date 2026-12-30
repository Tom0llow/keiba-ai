"""Provide the public orchestration API for JRA-VAN race-data retrieval."""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TypeVar

from configuration.data_paths import DataPaths
from domain.race_key import RaceKey
from jra_van_retriever.acquisition.acquisition_lock import (
    AcquisitionLock,
    RaceDayRunLock,
    progress_ledger_path,
)
from jra_van_retriever.acquisition.jvlink_runner import JVLinkToSQLiteRunner
from jra_van_retriever.acquisition.odds_archive import OddsArchive
from jra_van_retriever.acquisition.setting_xml import JVLinkSettingBuilder
from jra_van_retriever.config.profiles import JVLinkConfig, JVLinkProfile
from jra_van_retriever.config.validation import validate_historical_odds_batch
from jra_van_retriever.progress.race_day_state import RefreshRecord, write_refresh
from jra_van_retriever.workflows.historical_basic import HistoricalBasicRetriever
from jra_van_retriever.workflows.historical_odds import (
    WeeklyBatchResult,
    WeeklyHistoricalOddsRetriever,
)
from jra_van_retriever.workflows.historical_odds_legacy import LegacyHistoricalOddsRetriever
from jra_van_retriever.workflows.latest import LatestRetriever
from jra_van_retriever.workflows.race_day_odds import (
    CaptureReport,
    RaceDayOddsRetriever,
    RaceDayOddsRunResult,
)
from jra_van_retriever.workflows.race_day_odds_plan import CapturePlan
from jra_van_retriever.workflows.race_day_payouts import (
    ProvisionalPayouts,
    RaceDayPayoutRetriever,
)
from jra_van_retriever.workflows.realtime import RealtimeRetriever

T = TypeVar("T")


class HistoricalRetriever:
    """Preserve the existing combined base-and-odds Python retrieval API."""

    def __init__(
        self,
        runner: JVLinkToSQLiteRunner,
        database: Path,
        setting_builder: JVLinkSettingBuilder,
        archive: OddsArchive,
        historical_profile: JVLinkProfile,
        odds_profile: JVLinkProfile,
    ) -> None:
        self._basic = HistoricalBasicRetriever(
            runner, database, setting_builder, historical_profile
        )
        self._odds = LegacyHistoricalOddsRetriever(
            runner, database, setting_builder, archive, odds_profile
        )

    def retrieve_basic(self) -> None:
        """Run only the historical base workflow."""
        self._basic.retrieve_basic()

    def retrieve(self) -> int:
        """Run base then odds using the existing combined temporary lifecycle."""
        with tempfile.TemporaryDirectory(prefix="keiba-ai-historical-") as temporary_directory:
            temporary_path = Path(temporary_directory)
            self._basic.retrieve_into(temporary_path)
            return self._odds.retrieve_into(temporary_path)

    def iter_race_keys(self, *, start_date: date) -> Iterator[RaceKey]:
        """Yield odds race keys after closing the source observation connection."""
        yield from self._odds.iter_race_keys(start_date=start_date)


class JraVanRetriever:
    """Coordinate historical, latest, and prediction-time retrieval."""

    def __init__(
        self,
        *,
        paths: DataPaths,
        jvlink: JVLinkConfig,
        timeout_seconds: float | None = None,
        create_runtime: bool = True,
        validate_executable: bool = True,
    ) -> None:
        if create_runtime:
            paths.jvlink_runtime_dir.mkdir(parents=True, exist_ok=True)
            paths.raw_db.parent.mkdir(parents=True, exist_ok=True)
        self._raw_db = paths.raw_db
        self._runtime_dir = paths.jvlink_runtime_dir
        self._ledger_path = progress_ledger_path(paths)
        self._odds_profile = jvlink.historical_odds
        self._odds_batch = jvlink.historical_odds_batch
        runner = JVLinkToSQLiteRunner(
            jvlink.executable,
            paths.raw_db,
            timeout_seconds=timeout_seconds,
            validate_executable=validate_executable,
        )
        builder = JVLinkSettingBuilder(jvlink.seed_setting)
        archive = self._archive = OddsArchive(paths.raw_db)
        self._historical = HistoricalRetriever(
            runner,
            paths.raw_db,
            builder,
            archive,
            jvlink.historical,
            jvlink.historical_odds,
        )
        self._latest = LatestRetriever(
            runner,
            builder,
            jvlink.latest,
            paths.jvlink_runtime_dir / "latest.xml",
        )
        self._realtime = RealtimeRetriever(
            runner,
            builder,
            archive,
            jvlink.realtime_history,
            jvlink.realtime_current,
        )
        if jvlink.race_day_odds is None:
            self._race_day_odds = None
            self._race_day_payouts = None
        else:
            payout_timeout = float(jvlink.race_day_odds.execution_timeout_seconds)
            self._race_day_payouts = RaceDayPayoutRetriever(
                lambda database: JVLinkToSQLiteRunner(
                    jvlink.executable,
                    database,
                    timeout_seconds=payout_timeout,
                    validate_executable=validate_executable,
                ),
                builder,
                paths.raw_db,
                self._ledger_path,
                paths.jvlink_runtime_dir,
            )
            race_day_odds_runner = JVLinkToSQLiteRunner(
                jvlink.executable,
                paths.raw_db,
                timeout_seconds=float(jvlink.race_day_odds.execution_timeout_seconds),
                validate_executable=validate_executable,
            )
            race_day_tc_runner = JVLinkToSQLiteRunner(
                jvlink.executable,
                paths.raw_db,
                timeout_seconds=float(jvlink.race_day_odds.tc_check_timeout_seconds),
                validate_executable=validate_executable,
            )
            self._race_day_odds = RaceDayOddsRetriever(
                race_day_odds_runner,
                builder,
                archive,
                jvlink.race_day_odds,
                paths.raw_db,
                self._ledger_path,
                paths.jvlink_runtime_dir,
                tc_runner=race_day_tc_runner,
                prediction_profile=(
                    jvlink.realtime_history
                    if jvlink.race_day_odds.prediction_offset_minutes is not None
                    else None
                ),
            )
        self._weekly = (
            WeeklyHistoricalOddsRetriever(
                runner,
                paths.raw_db,
                builder,
                archive,
                jvlink.historical_odds,
                jvlink.historical_odds_batch,
                paths.jvlink_runtime_dir,
            )
            if jvlink.historical_odds_batch is not None
            else None
        )

    @classmethod
    def from_toml(
        cls,
        *,
        data_config: Path,
        jvlink_config: Path,
        timeout_seconds: float | None = None,
        create_runtime: bool = True,
        validate_executable: bool = True,
    ) -> JraVanRetriever:
        """Construct the retriever from repository TOML configuration."""
        return cls(
            paths=DataPaths.from_toml(data_config),
            jvlink=JVLinkConfig.from_toml(jvlink_config),
            timeout_seconds=timeout_seconds,
            create_runtime=create_runtime,
            validate_executable=validate_executable,
        )

    def retrieve_historical_basic(self, publisher: Callable[[], object] | None = None) -> None:
        """Retrieve configured historical base data and optionally publish under the lock."""
        with AcquisitionLock(self._raw_db, self._ledger_path) as lock:
            lock.bind()
            self._historical.retrieve_basic()
            if publisher is not None:
                publisher()

    def retrieve_historical(self) -> int:
        """Keep the legacy combined retrieval API for existing Python callers."""
        with AcquisitionLock(self._raw_db, self._ledger_path) as lock:
            lock.bind()
            return self._historical.retrieve()

    def retrieve_historical_odds(
        self,
        *,
        plan_only: bool = False,
        recover: bool = False,
        raw_only: bool = False,
    ) -> WeeklyBatchResult:
        """Run one manual year-scoped historical odds batch."""
        if self._weekly is None:
            raise ValueError("[historical_odds.batch] is required for historical-odds")
        assert self._odds_batch is not None
        validate_historical_odds_batch(self._odds_profile, self._odds_batch)
        return self._weekly.run(plan_only=plan_only, recover=recover, raw_only=raw_only)

    def confirm_historical_odds_provider_missing(
        self, race_key: RaceKey, specs: frozenset[str]
    ) -> int:
        """Confirm empty-response failures as provider-side gaps."""
        if self._weekly is None:
            raise ValueError("[historical_odds.batch] is required for historical-odds")
        assert self._odds_batch is not None
        validate_historical_odds_batch(self._odds_profile, self._odds_batch)
        return self._weekly.confirm_provider_missing(race_key, specs)

    def publish_historical_odds(self, publisher: Callable[[], T]) -> T | None:
        """Publish all raw-complete historical odds years in one snapshot."""
        if self._weekly is None:
            raise ValueError("[historical_odds.batch] is required for historical-odds")
        assert self._odds_batch is not None
        validate_historical_odds_batch(self._odds_profile, self._odds_batch)
        return self._weekly.publish_complete(publisher)

    def retrieve_latest(
        self,
        publisher: Callable[[], object] | None = None,
        *,
        within_race_day_run: bool = False,
    ) -> None:
        """Retrieve the latest incremental race data and optionally publish under the lock.

        A retrieval is recorded only when JV-Link reported no error for any DataSpec, so that
        a race-day run can tell whether the race cards are recent (ADR-059). Only the holder of ``RaceDayRunLock`` may pass
        ``within_race_day_run``.
        """
        with AcquisitionLock(
            self._raw_db, self._ledger_path, within_race_day_run=within_race_day_run
        ) as lock:
            lock.bind()
            started_at = datetime.now(UTC)
            # JVLinkToSQLite may exit normally although JV-Link refused a DataSpec or its
            # download failed. "Nothing new" is not an error.
            result = self._latest.retrieve()
            errors = dict(sorted((result.fatal_returncodes | result.other_errors).items()))
            if errors:
                print(f"latest retrieval is not counted as recent: {errors}", file=sys.stderr)
            else:
                self._record_refresh(started_at)
            if publisher is not None:
                publisher()

    def _record_refresh(self, started_at: datetime) -> None:
        try:
            write_refresh(self._runtime_dir, RefreshRecord(started_at, datetime.now(UTC)))
        except OSError as exc:
            # The retrieval itself succeeded; a race-day run then refreshes again.
            print(f"latest retrieval time not recorded: {exc}", file=sys.stderr)

    def retrieve_realtime(
        self,
        *,
        race_date: date,
        jyo_code: str,
        kaiji: str,
        nichiji: str,
        race_number: str,
    ) -> int:
        """Retrieve prediction-time O1/O2 odds for one target race."""
        with AcquisitionLock(self._raw_db, self._ledger_path) as lock:
            lock.bind()
            return self._realtime.retrieve(
                RaceKey(race_date, jyo_code, kaiji, nichiji, race_number)
            )

    def retrieve_race_day_odds(
        self,
        race_date: date,
        *,
        reporter: Callable[[CaptureReport], None] | None = None,
        recovery_reporter: Callable[[int], None] | None = None,
        publisher: Callable[[RaceKey], object] | None = None,
        max_consecutive_failures: int | None = None,
        resuming: bool = False,
        run_lock_held: bool = False,
    ) -> RaceDayOddsRunResult:
        """Capture all configured pre-race odds observations for one date.

        ``publisher`` publishes each race after its prediction fetch (ADR-037). See
        ``RaceDayOddsRetriever.retrieve`` for the options of an automatic run (ADR-059).
        """
        if self._race_day_odds is None:
            raise ValueError("[race_day_odds] is required for race-day-odds")
        return self._race_day_odds.retrieve(
            race_date,
            reporter=reporter,
            recovery_reporter=recovery_reporter,
            publisher=publisher,
            max_consecutive_failures=max_consecutive_failures,
            resuming=resuming,
            run_lock_held=run_lock_held,
        )

    def race_day_run_lock(self) -> RaceDayRunLock:
        """Return the lock that reserves the raw database for a day of captures."""
        return RaceDayRunLock(self._raw_db)

    def race_day_plans(self, race_date: date) -> tuple[CapturePlan, ...]:
        """Return the date's planned captures, or none when it has no JRA race."""
        if self._race_day_odds is None:
            raise ValueError("[race_day_odds] is required for race-day-odds")
        return self._race_day_odds.plans(race_date)

    def race_day_pending(self, race_date: date) -> tuple[CapturePlan, ...]:
        """Return the date's planned captures without a final log record."""
        if self._race_day_odds is None:
            raise ValueError("[race_day_odds] is required for race-day-odds")
        return self._race_day_odds.pending(race_date)

    def race_day_starts(self, race_date: date) -> dict[str, datetime]:
        """Return the start of each race of the date by race ID, with announced changes."""
        if self._race_day_odds is None:
            raise ValueError("[race_day_odds] is required for race-day-odds")
        return self._race_day_odds.starts(race_date)

    def race_day_capture_is_late(self, plan: CapturePlan, at: datetime) -> bool:
        """Return whether the planned capture can no longer run at this time."""
        if self._race_day_odds is None:
            raise ValueError("[race_day_odds] is required for race-day-odds")
        return self._race_day_odds.is_late(plan, at)

    def race_day_status_counts(self, race_date: date) -> dict[tuple[str, int], dict[str, int]]:
        """Return the date's results by (kind, minutes before the start) and status."""
        return self._archive.capture_status_counts((f"{race_date:%Y}", f"{race_date:%m%d}"))

    def retrieve_race_day_payouts(self, race_date: date) -> int:
        """Store the date's provisional payouts and return their number (ADR-066).

        Only the holder of ``race_day_run_lock`` may call it. The raw database is unchanged.
        """
        if self._race_day_payouts is None:
            raise ValueError("[race_day_odds] is required for race-day payouts")
        return self._race_day_payouts.retrieve(race_date)

    def race_day_payouts(self, race_date: date) -> ProvisionalPayouts:
        """Return the date's stored provisional payouts, empty when there are none."""
        if self._race_day_payouts is None:
            raise ValueError("[race_day_odds] is required for race-day payouts")
        return self._race_day_payouts.read(race_date)

    def recover_race_day_odds(self, *, within_race_day_run: bool = False) -> int:
        """Recover interrupted race-day captures without capturing any odds."""
        if self._race_day_odds is None:
            raise ValueError("[race_day_odds] is required for race-day-odds")
        return self._race_day_odds.recover(within_race_day_run=within_race_day_run)


# Keep the existing documented acquisition API name at its new owning module.
DataRetriever = JraVanRetriever
