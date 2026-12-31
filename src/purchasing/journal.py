"""Keep what the purchases of this PC must never forget: what was sent and whether to stop.

One directory serves every checkout, so a race sent from one is known to all. A race has at most
one ``<race_id>.sending.json``, created before anything can be sent and never deleted. Without
an ``accepted`` or ``not_accepted`` result beside it, its outcome is unknown and no further
purchase is allowed until a person has checked it on the voting site.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Literal, cast

from data.storage.file_replacer import create_file, replace_file_if_unchanged
from purchasing.order import OrderBet, PurchaseOrder, race_key

Outcome = Literal["accepted", "not_accepted", "unknown"]
_FORMAT_VERSION: Final = 1
_SETTLED: Final = frozenset({"accepted", "not_accepted"})
_SENDING = ".sending.json"
_RESULT = ".result.json"


class JournalError(RuntimeError):
    """The journal does not allow the requested change."""


@dataclass(frozen=True)
class SentRace:
    """One race that was sent, or could have been.

    Attributes:
        race_id: Race ID as it was given.
        bets: Bets of the order; empty when the record cannot be read.
        outcome: What is known about the sending.
        started_at: Time of the record; None when the record cannot be read.
    """

    race_id: str
    bets: tuple[OrderBet, ...]
    outcome: Outcome
    started_at: datetime | None


class PurchaseJournal:
    """Read and change the purchase state in one directory."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._races = directory / "races"
        self._enabled = directory / "enabled"
        self._stopped = directory / "stopped"

    @property
    def lock_path(self) -> Path:
        """Return the file that one purchase at a time locks; its directory exists."""
        self._races.mkdir(parents=True, exist_ok=True)
        return self._directory / "purchase.lock"

    @property
    def enabled(self) -> bool:
        """Return whether a person has enabled purchases on this PC."""
        return self._enabled.is_file()

    @property
    def stop_reason(self) -> str | None:
        """Return why purchases are stopped, or None."""
        try:
            return self._stopped.read_text(encoding="utf-8").strip() or "no reason recorded"
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError):
            return "the stop mark cannot be read"

    def enable(self) -> None:
        """Allow purchases on this PC."""
        self._mark(self._enabled, "")

    def disable(self) -> None:
        """Return to the initial state, in which nothing is bought."""
        self._enabled.unlink(missing_ok=True)

    def stop(self, reason: str) -> None:
        """Stop all purchases until ``resume``; the first reason is kept."""
        self._mark(self._stopped, reason)

    def resume(self) -> None:
        """Remove the stop mark."""
        self._stopped.unlink(missing_ok=True)

    def was_sent(self, race_id: str) -> bool:
        """Return whether this race was ever sent, whatever came of it."""
        return self._path(race_id, _SENDING).exists()

    def sent_races(self) -> tuple[SentRace, ...]:
        """Return every race that was sent, in race order.

        Raises:
            JournalError: If a record cannot be read, unless a person has settled the race as
                not accepted; nothing may be bought then.
        """
        return tuple(self._sent_race(race_id) for race_id in self._sent_ids())

    def begin_sending(self, order: PurchaseOrder, now: datetime) -> None:
        """Record that this race may be sent from now on.

        Raises:
            JournalError: If the race was sent before, also under another meeting or day number.
            OSError: If the record cannot be written; nothing may be sent then.
        """
        key = race_key(order.race_id)
        if any(race_key(race_id) == key for race_id in self._sent_ids()):
            raise JournalError(f"race {order.race_id} was sent before")
        record = {
            "bets": [
                {"bet_type": bet.bet_type, "selection": bet.selection, "stake_yen": bet.stake_yen}
                for bet in order.bets
            ],
            "format_version": _FORMAT_VERSION,
            "race_id": order.race_id,
            "started_at": now.isoformat(),
        }
        self._races.mkdir(parents=True, exist_ok=True)
        try:
            create_file(self._path(order.race_id, _SENDING), _encode(record))
        except FileExistsError:
            raise JournalError(f"race {order.race_id} was sent before") from None

    def outcome(self, race_id: str) -> Outcome | None:
        """Return the outcome of one race, or None when it was never sent."""
        return self._outcome(race_id) if self.was_sent(race_id) else None

    def check_open(self, race_id: str) -> None:
        """Check that a person may settle this race or correct how it was settled.

        Only a purchase that the system saw accepted stays as it is, and only while its record
        can be read; otherwise nobody could go on.

        Raises:
            JournalError: If the race was not sent or the system saw it accepted.
        """
        if not self.was_sent(race_id):
            raise JournalError(f"race {race_id} was not sent")
        seen = self._outcome(race_id) == "accepted" and not self._by_person(race_id)
        if seen and self._read_sending(race_id) is not None:
            raise JournalError(f"race {race_id} is already settled as accepted")

    def finish(
        self,
        race_id: str,
        outcome: Outcome,
        now: datetime,
        *,
        by_person: bool,
        reason: str | None = None,
    ) -> None:
        """Record the outcome of a sent race and, for the system, a short reason code.

        Raises:
            JournalError: If the race was not sent or the system saw it accepted.
        """
        self.check_open(race_id)
        path = self._path(race_id, _RESULT)
        record = _encode(
            {
                "by_person": by_person,
                "format_version": _FORMAT_VERSION,
                "outcome": outcome,
                "reason": reason,
                "recorded_at": now.isoformat(),
            }
        )
        try:
            create_file(path, record)
        except FileExistsError:
            replace_file_if_unchanged(path, record, expected=path.read_bytes())

    def _sent_ids(self) -> list[str]:
        if not self._races.is_dir():
            return []
        names = sorted(path.name for path in self._races.iterdir())
        return [name.removesuffix(_SENDING) for name in names if name.endswith(_SENDING)]

    def _sent_race(self, race_id: str) -> SentRace:
        outcome = self._outcome(race_id)
        record = self._read_sending(race_id)
        if record is None:
            if outcome == "not_accepted":
                return SentRace(race_id, (), outcome, None)
            raise JournalError(
                f"the record of race {race_id} cannot be read; check the race on the voting "
                "site, record what was bought, then run purchase resolve --outcome not-accepted"
            )
        bets, started_at = record
        return SentRace(race_id, bets, outcome, started_at)

    def _read_sending(self, race_id: str) -> tuple[tuple[OrderBet, ...], datetime] | None:
        try:
            record = json.loads(self._path(race_id, _SENDING).read_bytes())
            if record["race_id"] != race_id or record["format_version"] != _FORMAT_VERSION:
                return None
            bets = tuple(
                OrderBet(bet["bet_type"], bet["selection"], int(bet["stake_yen"]))
                for bet in record["bets"]
            )
            return bets, datetime.fromisoformat(record["started_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _outcome(self, race_id: str) -> Outcome:
        try:
            outcome = json.loads(self._path(race_id, _RESULT).read_bytes())["outcome"]
        except (OSError, ValueError, KeyError, TypeError):
            return "unknown"
        return cast(Outcome, outcome) if outcome in _SETTLED else "unknown"

    def _by_person(self, race_id: str) -> bool:
        record = json.loads(self._path(race_id, _RESULT).read_bytes())
        return record.get("by_person") is not False

    def _path(self, race_id: str, suffix: str) -> Path:
        return self._races / f"{race_id}{suffix}"

    def _mark(self, path: Path, text: str) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        try:
            create_file(path, f"{text}\n".encode())
        except FileExistsError:
            return


def _encode(record: dict[str, object]) -> bytes:
    return (json.dumps(record, sort_keys=True) + "\n").encode("ascii")
