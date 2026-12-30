"""Run the automatic race-day captures and their notices (ADR-059, ADR-066)."""

from __future__ import annotations

import io
import sqlite3
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout, suppress
from datetime import date, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import Annotated, TextIO
from zoneinfo import ZoneInfo

import typer

from cli.notification import DiscordNotifier
from cli.options import DataConfigOption, JVLinkConfigOption
from configuration.data_paths import DataPaths
from data.storage.snapshot_builder import SnapshotBuilder
from jra_van_retriever.acquisition.acquisition_lock import RaceDayRunActive, RaceDayRunLock
from jra_van_retriever.acquisition.windows_process import process_with_image_name_exists
from jra_van_retriever.config.profiles import (
    JVLinkConfig,
    ProfitReportProfile,
    RaceDayAutomationProfile,
)
from jra_van_retriever.retriever import DataRetriever
from jra_van_retriever.workflows.race_day_automation import RaceDayAutomation, Reporter
from jra_van_retriever.workflows.race_day_odds import CaptureReport, RaceDayOddsRunResult
from jra_van_retriever.workflows.race_day_odds_plan import CapturePlan

_JST = ZoneInfo("Asia/Tokyo")
_AGENT_IMAGE = "JVLinkAgent.exe"
_LOG_DAYS = 30


class RetrieverOperations:
    """Connect the automatic run to the retriever, the Parquet publisher and Windows."""

    def __init__(self, data_config: Path, jvlink_config: Path) -> None:
        self._data_config = data_config
        self._jvlink_config = jvlink_config

    @cached_property
    def _retriever(self) -> DataRetriever:
        # Built on first use, so that the run can announce a missing executable.
        return self._create(None)

    def _create(self, timeout_seconds: float | None) -> DataRetriever:
        return DataRetriever.from_toml(
            data_config=self._data_config,
            jvlink_config=self._jvlink_config,
            timeout_seconds=timeout_seconds,
        )

    def run_lock(self) -> RaceDayRunLock:
        """Reserve the raw database for the whole run."""
        return self._retriever.race_day_run_lock()

    def recover(self) -> int:
        """Finish interrupted captures and return their number."""
        return self._retriever.recover_race_day_odds(within_race_day_run=True)

    def refresh(self, timeout_seconds: float) -> None:
        """Retrieve the latest raw race data without publishing a complete snapshot."""
        self._create(timeout_seconds).retrieve_latest(within_race_day_run=True)

    def plans(self, race_date: date) -> tuple[CapturePlan, ...]:
        """Return the date's planned captures in time order, or none without races."""
        return self._retriever.race_day_plans(race_date)

    def pending(self, race_date: date) -> tuple[CapturePlan, ...]:
        """Return the planned captures that have no final log record yet."""
        return self._retriever.race_day_pending(race_date)

    def is_late(self, plan: CapturePlan, at: datetime) -> bool:
        """Return whether the capture can no longer run at this time."""
        return self._retriever.race_day_capture_is_late(plan, at)

    def capture(
        self, race_date: date, reporter: Reporter, max_consecutive_failures: int, resuming: bool
    ) -> RaceDayOddsRunResult:
        """Run the date's remaining captures until the end or a stop."""

        def report(capture: CaptureReport) -> None:
            print(capture.describe())
            reporter(capture)

        return self._retriever.retrieve_race_day_odds(
            race_date,
            reporter=report,
            # The live feature command reads each race's published prediction fetch (ADR-037).
            publisher=SnapshotBuilder.from_toml(self._data_config).update_race,
            max_consecutive_failures=max_consecutive_failures,
            resuming=resuming,
            run_lock_held=True,
        )

    def agent_running(self) -> bool:
        """Return whether the JV-Link agent process exists."""
        return process_with_image_name_exists(_AGENT_IMAGE)

    def status_counts(self, race_date: date) -> dict[tuple[str, int], dict[str, int]]:
        """Return the whole day's results by (kind, minutes before the start) and status."""
        return self._retriever.race_day_status_counts(race_date)


def race_day_run(
    data_config: DataConfigOption = Path("configs/data.toml"),
    jvlink_config: JVLinkConfigOption = Path("configs/jvlink.toml"),
) -> None:
    """Capture today's race-day odds if today is a race day, recovering from stops.

    The scheduled task starts this command every five minutes; it ends at once when
    nothing is left to do. After the day's captures it also sends the profit of the
    recorded purchases, when that is configured.
    """
    runtime_dir = DataPaths.from_toml(data_config).jvlink_runtime_dir
    now = datetime.now(_JST)
    with _daily_log(runtime_dir / "race-day" / "logs", now):
        print(f"race-day run started at {now.isoformat(timespec='seconds')}")
        try:
            settings = _settings(jvlink_config)
            code = RaceDayAutomation(
                RetrieverOperations(data_config, jvlink_config),
                settings,
                runtime_dir,
                DiscordNotifier(settings.webhook_url_file).send,
            ).run()
            _send_profit_reports(data_config, jvlink_config)
        except KeyboardInterrupt:
            code = 130
        except Exception:
            # The task has no console, so the log must show why nothing can start.
            traceback.print_exc()
            raise
        print(f"race-day run ended with exit code {code}")
    if code:
        raise typer.Exit(code=code)


def race_day_test_notification(
    jvlink_config: JVLinkConfigOption = Path("configs/jvlink.toml"),
    wait_seconds: Annotated[
        float, typer.Option("--wait-seconds", min=1.0, help="Time to wait for the answer.")
    ] = 20.0,
    profit: Annotated[
        bool, typer.Option("--profit", help="Test the webhook of the daily profit notice.")
    ] = False,
) -> None:
    """Send one test notice to the configured Discord webhook."""
    if profit:
        name, address = "収支", _profit_settings(jvlink_config).webhook_url_file
    else:
        name, address = "オッズ取得", _settings(jvlink_config).webhook_url_file
    try:
        sent = (
            DiscordNotifier(address)
            .send(f"🔔 {name}の通知のテストです。")
            .result(timeout=wait_seconds)
        )
    except TimeoutError:
        sent = False
    if not sent:
        typer.echo("test notice was not accepted", err=True)
        raise typer.Exit(code=1)
    typer.echo("test notice sent")


def race_day_report_profit(
    day: Annotated[
        datetime, typer.Option("--date", formats=["%Y-%m-%d"], help="Race day (YYYY-MM-DD).")
    ],
    data_config: DataConfigOption = Path("configs/data.toml"),
    jvlink_config: JVLinkConfigOption = Path("configs/jvlink.toml"),
) -> None:
    """Print the profit notice of one race day without sending or retrieving anything."""
    from cli.profit_report import profit_report_text

    settings = _profit_settings(jvlink_config)
    try:
        text = profit_report_text(data_config, jvlink_config, settings, day.date())
    except (OSError, ValueError, sqlite3.Error) as exc:
        typer.echo(f"race-day report-profit failed: {' '.join(str(exc).split())}", err=True)
        raise typer.Exit(code=1) from exc
    # A redirected Windows console may not know every character of the notice.
    encoding = sys.stdout.encoding or "utf-8"
    typer.echo(text.encode(encoding, errors="replace").decode(encoding))


def _send_profit_reports(data_config: Path, jvlink_config: Path) -> None:
    """Send the due profit notices; a failure never changes the result of the captures."""
    try:
        settings = ProfitReportProfile.from_toml(jvlink_config)
        if settings is None:
            return
        # The settlement modules are needed by this step alone.
        from cli.profit_report import send_due_profit_reports

        send_due_profit_reports(data_config, jvlink_config, settings)
    except RaceDayRunActive:
        print("profit report: skipped, another race-day run is active", file=sys.stderr)
    except Exception:
        # The next start repeats the step.
        print("profit report: failed", file=sys.stderr)
        traceback.print_exc()


def _profit_settings(jvlink_config: Path) -> ProfitReportProfile:
    settings = ProfitReportProfile.from_toml(jvlink_config)
    if settings is None:
        raise typer.BadParameter("the JVLink config has no [profit_report] section")
    return settings


def _settings(jvlink_config: Path) -> RaceDayAutomationProfile:
    settings = JVLinkConfig.from_toml(jvlink_config).race_day_automation
    if settings is None:
        raise typer.BadParameter("the JVLink config has no [race_day_automation] section")
    return settings


class _BestEffortLog(io.TextIOBase):
    """Write to the log file, dropping text that the disk does not accept."""

    def __init__(self, file: TextIO) -> None:
        self._file = file

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        with suppress(OSError):
            self._file.write(text)
        return len(text)

    def flush(self) -> None:
        with suppress(OSError, ValueError):
            self._file.flush()


@contextmanager
def _daily_log(directory: Path, now: datetime) -> Iterator[None]:
    """Append all output to the day's log; a log problem never stops the captures."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _remove_old_logs(directory, now.date())
        path = directory / f"run-{now:%Y%m%d}.log"
        file = path.open("a", encoding="utf-8", buffering=1, errors="replace")
    except OSError as exc:
        print(f"race-day log not opened: {exc}", file=sys.stderr)
        yield
        return
    log = _BestEffortLog(file)
    try:
        with redirect_stdout(log), redirect_stderr(log):
            yield
    finally:
        # Closing writes what is left, which a full disk refuses again.
        with suppress(OSError):
            file.close()


def _remove_old_logs(directory: Path, today: date) -> None:
    oldest = f"run-{today - timedelta(days=_LOG_DAYS):%Y%m%d}.log"
    for path in directory.glob("run-????????.log"):
        if path.name < oldest:
            # A log that another program holds open is removed on a later day.
            with suppress(OSError):
                path.unlink()
