"""Serialize application acquisition and bind one raw database to its ledger."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from types import TracebackType
from typing import BinaryIO

from configuration.data_paths import DataPaths
from jra_van_retriever.contracts.odds import ARCHIVE_CAPTURE_LOG

_RUN_LOCK_ATTEMPTS = 5
_RUN_LOCK_RETRY_SECONDS = 0.1


class AcquisitionBlocked(RuntimeError):
    """Refuse acquisition while another writer or unresolved request exists."""


class RaceDayRunActive(AcquisitionBlocked):
    """Refuse raw database use while race-day captures run for the day (ADR-059)."""

    def __init__(self) -> None:
        super().__init__("race-day-odds is running for this raw database; retry after it ends")


def progress_ledger_path(paths: DataPaths) -> Path:
    """Return the acquisition ledger bound to the configured raw database."""
    return paths.jvlink_runtime_dir / "historical-odds-progress.db"


def canonical_path(path: Path) -> str:
    """Return the canonical local path used in acquisition bindings."""
    return os.path.normcase(str(path.expanduser().resolve()))


def check_unresolved(ledger: Path) -> None:
    """Reject unconfirmed executions without changing the progress database."""
    if not ledger.exists():
        return
    with closing(sqlite3.connect(f"{ledger.resolve().as_uri()}?mode=ro", uri=True)) as database:
        if database.execute("SELECT 1 FROM race_specs WHERE state = 'running' LIMIT 1").fetchone():
            raise AcquisitionBlocked(
                "unresolved running request; verify the child process and recover staging first"
            )
        row = database.execute(
            "SELECT value FROM metadata WHERE key = 'recovery_required'"
        ).fetchone()
        if row is None or row[0] != "false":
            raise AcquisitionBlocked(
                "unquarantined staging or invalid recovery state; acquisition is blocked"
            )


def check_unresolved_capture(raw_db: Path) -> None:
    """Reject a new writer while a race-day capture remains unconfirmed."""
    if not raw_db.is_file():
        return
    # Open read-write (but only read): a read-only connection cannot roll back a hot
    # rollback journal left by an interrupted writer and would block every mode.
    with closing(sqlite3.connect(raw_db.resolve())) as database:
        exists = database.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (ARCHIVE_CAPTURE_LOG,),
        ).fetchone()
        if exists is None:
            return
        if database.execute(
            f'SELECT 1 FROM "{ARCHIVE_CAPTURE_LOG}" WHERE status = ? LIMIT 1',
            ("running",),
        ).fetchone():
            raise AcquisitionBlocked(
                "unresolved race-day odds capture; "
                "run --retrieve --mode=race-day-odds --recover first"
            )


class RaceDayRunLock:
    """Reserve one raw database for a day of race-day captures.

    ``AcquisitionLock`` is released between captures, so every other user of the raw
    database checks this lock right after taking ``AcquisitionLock``. Neither lock waits
    for its holder, so their order cannot deadlock.
    """

    def __init__(self, raw_db: Path) -> None:
        self.path = _run_lock_path(raw_db)
        self._file: BinaryIO | None = None

    def __enter__(self) -> RaceDayRunLock:
        for attempt in range(_RUN_LOCK_ATTEMPTS):
            self._file = _open_locked(self.path)
            if self._file is not None:
                return self
            # Another mode's check holds the lock only for a moment.
            if attempt < _RUN_LOCK_ATTEMPTS - 1:
                time.sleep(_RUN_LOCK_RETRY_SECONDS)
        raise RaceDayRunActive

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._file is not None:
            file, self._file = self._file, None
            _close_locked(file)


def refuse_during_race_day_run(raw_db: Path) -> None:
    """Refuse a long read without a lock: it would block the writes of a race-day run."""
    if _race_day_run_active(raw_db.expanduser().resolve()):
        raise RaceDayRunActive


def publication_lock(paths: DataPaths) -> AcquisitionLock:
    """Return the lock for a complete Parquet output that acquires nothing.

    Its long read blocks raw database writers (ADR-059). The output uses neither the ledger
    nor unresolved requests and captures, so none of them refuses it.
    """
    return AcquisitionLock(
        paths.raw_db,
        progress_ledger_path(paths),
        allow_unresolved=True,
        allow_unresolved_capture=True,
        check_binding=False,
    )


class AcquisitionLock:
    """Hold a nonblocking OS lock released automatically on process termination.

    ``within_race_day_run`` is only for the process that holds ``RaceDayRunLock``.
    """

    def __init__(
        self,
        raw_db: Path,
        ledger: Path,
        *,
        allow_unresolved: bool = False,
        allow_unresolved_capture: bool = False,
        within_race_day_run: bool = False,
        check_binding: bool = True,
    ) -> None:
        self.raw_db = raw_db.expanduser().resolve()
        self.ledger = ledger.expanduser().resolve()
        self.allow_unresolved = allow_unresolved
        self.allow_unresolved_capture = allow_unresolved_capture
        self.within_race_day_run = within_race_day_run
        self.check_binding = check_binding
        self.path = Path(f"{self.raw_db}.acquisition.lock")
        self._file: BinaryIO | None = None

    def __enter__(self) -> AcquisitionLock:
        self._file = _open_locked(self.path)
        # A mode that the race-day run refuses holds this lock only for a moment.
        for _ in range(_RUN_LOCK_ATTEMPTS - 1 if self.within_race_day_run else 0):
            if self._file is not None:
                break
            time.sleep(_RUN_LOCK_RETRY_SECONDS)
            self._file = _open_locked(self.path)
        if self._file is None:
            raise AcquisitionBlocked("another acquisition process holds the raw database lock")
        try:
            if not self.within_race_day_run and _race_day_run_active(self.raw_db):
                raise RaceDayRunActive
            self._file.seek(1)
            content = self._file.read()
            if content and self.check_binding:
                try:
                    self._validate_binding(json.loads(content))
                except (TypeError, ValueError) as exc:
                    raise AcquisitionBlocked("raw database lock binding is invalid") from exc
            if not self.allow_unresolved_capture:
                try:
                    check_unresolved_capture(self.raw_db)
                except sqlite3.DatabaseError as exc:
                    raise AcquisitionBlocked(
                        "race-day capture log is incomplete or invalid"
                    ) from exc
            if not self.allow_unresolved:
                try:
                    check_unresolved(self.ledger)
                except sqlite3.DatabaseError as exc:
                    raise AcquisitionBlocked("progress ledger is incomplete or invalid") from exc
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _validate_binding(self, binding: object) -> None:
        expected = {"raw_db": canonical_path(self.raw_db), "ledger": canonical_path(self.ledger)}
        if binding != expected:
            raise AcquisitionBlocked(
                "raw database is bound to another ledger/runtime; use its original configuration"
            )

    def bind(self) -> None:
        """Persist the raw/ledger correspondence while retaining the OS lock."""
        if self._file is None:
            raise RuntimeError("acquisition lock is not held")
        payload = {"raw_db": canonical_path(self.raw_db), "ledger": canonical_path(self.ledger)}
        self._file.seek(1)
        self._file.write(json.dumps(payload, sort_keys=True).encode("utf-8"))
        self._file.truncate()
        self._file.flush()
        os.fsync(self._file.fileno())

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._file is not None:
            file, self._file = self._file, None
            _close_locked(file)


def _run_lock_path(raw_db: Path) -> Path:
    return Path(f"{raw_db.expanduser().resolve()}.race-day.lock")


def _race_day_run_active(raw_db: Path) -> bool:
    path = _run_lock_path(raw_db)
    if not path.exists():
        return False
    file = _open_locked(path)
    if file is None:
        return True
    _close_locked(file)
    return False


def _open_locked(path: Path) -> BinaryIO | None:
    """Open and lock one lock file, or return None while another holder has it."""
    file = os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "r+b")
    try:
        if file.seek(0, os.SEEK_END) == 0:
            file.write(b"\0")
            file.flush()
        file.seek(0)
        _lock(file)
    except OSError:
        file.close()
        return None
    return file


def _close_locked(file: BinaryIO) -> None:
    try:
        _unlock(file)
    finally:
        file.close()


def _lock(file: BinaryIO) -> None:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(file: BinaryIO) -> None:
    file.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_UN)
