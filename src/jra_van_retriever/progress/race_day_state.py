"""Persist race-day run state as small JSON files beside the JV-Link runtime (ADR-059)."""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

FORMAT_VERSION = 1
# A reader that has the file open blocks os.replace on Windows for a moment.
_REPLACE_ATTEMPTS = 10
_REPLACE_RETRY_SECONDS = 0.05


@dataclass(frozen=True)
class RefreshRecord:
    """Represent the last successful retrieval of the latest raw race data."""

    started_at: datetime
    completed_at: datetime


def write_refresh(runtime_dir: Path, record: RefreshRecord) -> None:
    """Record a successful retrieval, whichever command ran it."""
    write_state(
        _refresh_path(runtime_dir),
        {
            "started_at": record.started_at.isoformat(),
            "completed_at": record.completed_at.isoformat(),
        },
    )


def read_refresh(runtime_dir: Path) -> RefreshRecord | None:
    """Return the last successful retrieval, or None when none is recorded validly."""
    state = read_state(_refresh_path(runtime_dir))
    if state is None:
        return None
    try:
        started_at = datetime.fromisoformat(str(state["started_at"]))
        completed_at = datetime.fromisoformat(str(state["completed_at"]))
    except (KeyError, ValueError):
        return None
    if started_at.tzinfo is None or completed_at.tzinfo is None:
        return None
    return RefreshRecord(started_at, completed_at)


def write_state(path: Path, values: Mapping[str, object]) -> None:
    """Atomically replace one state file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    content = json.dumps({"format_version": FORMAT_VERSION, **values}, ensure_ascii=False, indent=2)
    try:
        temporary.write_text(f"{content}\n", encoding="utf-8")
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_REPLACE_RETRY_SECONDS)
    finally:
        temporary.unlink(missing_ok=True)


def read_state(path: Path) -> dict[str, object] | None:
    """Return one state file, or None when it is missing.

    An unreadable file or another format version is moved aside to ``<name>.invalid`` and
    treated as missing: the state only avoids repeated work and notices.
    """
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(value, dict) and value.get("format_version") == FORMAT_VERSION:
            return value
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        pass
    with suppress(OSError):
        os.replace(path, path.with_name(f"{path.name}.invalid"))
    return None


def state_exists(path: Path) -> bool:
    """Return whether the state file exists, for callers to which "missing" means something.

    Raises:
        OSError: If the file exists but cannot be read now. ``read_state`` would treat it as
            missing and move it aside.
    """
    try:
        path.read_bytes()
    except FileNotFoundError:
        return False
    return True


def _refresh_path(runtime_dir: Path) -> Path:
    return runtime_dir / "race-day" / "refresh.json"
