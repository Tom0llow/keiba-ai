"""Hold one file as a lock that the operating system releases when the process ends."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import TracebackType
from typing import BinaryIO


class FileLockedError(RuntimeError):
    """Report that another process holds the lock."""


class FileLock:
    """Lock ``path`` without waiting; the file itself stays and is never deleted."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._file: BinaryIO | None = None

    def __enter__(self) -> FileLock:
        file = os.fdopen(os.open(self._path, os.O_CREAT | os.O_RDWR, 0o600), "r+b")
        try:
            _lock(file)
        except OSError:
            file.close()
            raise FileLockedError(f"{self._path.name} is held by another process") from None
        self._file = file
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._file is not None:
            file, self._file = self._file, None
            # Closing releases the lock on every platform.
            file.close()


def lock_beside(path: Path) -> FileLock:
    """Return the lock that every writer of ``path`` takes, as ``<name>.lock`` beside it."""
    return FileLock(path.with_name(f"{path.name}.lock"))


def _lock(file: BinaryIO) -> None:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


__all__ = ["FileLock", "FileLockedError", "lock_beside"]
