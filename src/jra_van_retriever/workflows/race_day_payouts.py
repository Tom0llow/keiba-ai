"""Retrieve one race day's provisional payouts without changing the raw database (ADR-066).

JV-Link provides payouts (0B12) minutes after a race, and the finalized ones a day or more
later. The provisional rows are needed only until then, so they are kept in a small state file
instead of the raw database.
"""

from __future__ import annotations

import sqlite3
import tempfile
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from jra_van_retriever.acquisition.acquisition_lock import AcquisitionLock
from jra_van_retriever.acquisition.jvlink_runner import (
    JVLinkToSQLiteError,
    JVLinkToSQLiteRunner,
)
from jra_van_retriever.acquisition.setting_xml import (
    JVLinkSettingBuilder,
    verify_realtime_date_key,
)
from jra_van_retriever.config.profiles import race_day_payout_profile
from jra_van_retriever.contracts.odds import KEY_COLUMNS
from jra_van_retriever.progress.race_day_state import read_state, state_exists, write_state

_PAYOUT_TABLE = "RT_HR_PAY"
_RACE_TABLE = "RT_RA_RACE"
_CANCELLED = "9"
_KEPT_DAYS = 14

type PayoutRow = dict[str, str | None]


@dataclass(frozen=True)
class ProvisionalPayouts:
    """Hold the provisional payout rows and the cancelled races of one race day."""

    rows: tuple[PayoutRow, ...]
    cancelled: tuple[str, ...]


class RaceDayPayoutRetriever:
    """Retrieve a race day's 0B12 response into a temporary database and keep its payouts."""

    def __init__(
        self,
        create_runner: Callable[[Path], JVLinkToSQLiteRunner],
        setting_builder: JVLinkSettingBuilder,
        raw_db: Path,
        ledger_path: Path,
        runtime_dir: Path,
    ) -> None:
        self._create_runner = create_runner
        self._setting_builder = setting_builder
        self._raw_db = raw_db
        self._ledger_path = ledger_path
        self._directory = runtime_dir / "race-day"

    def retrieve(self, race_date: date) -> int:
        """Store the date's provisional payouts and return the number of payout rows.

        The caller must hold ``RaceDayRunLock``. A response without data keeps the stored one.

        Raises:
            AcquisitionBlocked: If another process uses JV-Link or the raw database.
            JVLinkToSQLiteError: If the retrieval fails or JV-Link reports an error.
        """
        profile = race_day_payout_profile()
        specs = profile.realtime_data_specs
        # The lock only keeps other JV-Link users away. The raw database is not written, so
        # an unresolved request or capture is no reason to refuse.
        with (
            AcquisitionLock(
                self._raw_db,
                self._ledger_path,
                allow_unresolved=True,
                allow_unresolved_capture=True,
                within_race_day_run=True,
                check_binding=False,
            ),
            # A process that could not be killed may still hold the file on Windows.
            tempfile.TemporaryDirectory(
                prefix="keiba-ai-race-day-payouts-", ignore_cleanup_errors=True
            ) as temporary,
        ):
            directory = Path(temporary)
            database = directory / "payouts.db"
            setting = self._setting_builder.build(
                profile, directory / "payouts.xml", race_date=race_date
            )
            verify_realtime_date_key(setting, specs, race_date)
            runner = self._create_runner(database)
            runner.assert_not_running()
            result = runner.execute(setting, skip_last_modified_update=True)
            errors = result.fatal_returncodes | result.other_errors
            if errors:
                raise JVLinkToSQLiteError(f"JV-Link returned {errors}")
            payouts = _read_response(database, race_date)
        if payouts.rows or payouts.cancelled:
            write_state(
                self._path(race_date),
                {
                    "retrieved_at": datetime.now(UTC).isoformat(),
                    "rows": list(payouts.rows),
                    "cancelled": list(payouts.cancelled),
                },
            )
            self._remove_old(race_date)
        return len(payouts.rows)

    def read(self, race_date: date) -> ProvisionalPayouts:
        """Return the stored provisional payouts of the date, empty when there are none.

        Raises:
            OSError: If the file exists but cannot be read now. Without this, a race that was
                already settled would look undecided.
        """
        path = self._path(race_date)
        state = (read_state(path) if state_exists(path) else None) or {}
        rows, cancelled = state.get("rows"), state.get("cancelled")
        if (
            not isinstance(rows, list)
            or not all(isinstance(row, dict) and set(KEY_COLUMNS) <= row.keys() for row in rows)
            or not isinstance(cancelled, list)
        ):
            return ProvisionalPayouts((), ())
        return ProvisionalPayouts(tuple(rows), tuple(str(race_id) for race_id in cancelled))

    def _path(self, race_date: date) -> Path:
        return self._directory / f"payouts-{race_date:%Y%m%d}.json"

    def _remove_old(self, race_date: date) -> None:
        oldest = self._path(race_date - timedelta(days=_KEPT_DAYS)).name
        for path in self._directory.glob("payouts-????????.json"):
            if path.name < oldest:
                with suppress(OSError):
                    path.unlink()


def _read_response(database: Path, race_date: date) -> ProvisionalPayouts:
    if not database.is_file():
        # JVLinkToSQLite creates no database when JV-Link has no data.
        return ProvisionalPayouts((), ())
    key = (f"{race_date:%Y}", f"{race_date:%m%d}")
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        tables = {
            str(name)
            for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }

        def rows(table: str) -> list[PayoutRow]:
            if table not in tables:
                return []
            cursor = connection.execute(
                f'SELECT * FROM "{table}" WHERE idYear = ? AND idMonthDay = ?', key
            )
            return [dict(row) for row in cursor]

        return ProvisionalPayouts(
            tuple(rows(_PAYOUT_TABLE)),
            tuple(
                "".join(str(row[column]) for column in KEY_COLUMNS)
                for row in rows(_RACE_TABLE)
                if row["headDataKubun"] == _CANCELLED
            ),
        )
