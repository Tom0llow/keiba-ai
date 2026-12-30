"""Decide, run, recover and report one day of automatic race-day captures (ADR-059).

A Windows scheduled task starts ``RaceDayAutomation.run`` every five minutes. One run covers
the rest of the day, so a start only continues after a crash, a reboot or a given-up outage.
"""

from __future__ import annotations

import re
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from sqlite3 import Error as SQLiteError
from typing import Protocol
from zoneinfo import ZoneInfo

from jra_van_retriever.acquisition.acquisition_lock import AcquisitionBlocked, RaceDayRunActive
from jra_van_retriever.acquisition.jvlink_runner import JVLinkToSQLiteError
from jra_van_retriever.acquisition.windows_process import ProcessInspectionError
from jra_van_retriever.config.profiles import RaceDayAutomationProfile
from jra_van_retriever.progress.race_day_state import (
    RefreshRecord,
    read_refresh,
    read_state,
    write_state,
)
from jra_van_retriever.workflows.race_day_odds import (
    CaptureReport,
    RaceDayOddsRunResult,
    RaceDayOddsSetupError,
)
from jra_van_retriever.workflows.race_day_odds_plan import CapturePlan

_JST = ZoneInfo("Asia/Tokyo")
# A run does nothing outside this time of day (JST).
WINDOW_START = clock_time(6, 0)
WINDOW_END = clock_time(19, 0)
# Cards retrieved from this time on the previous day are recent enough.
_RECENT_REFRESH_START = clock_time(17, 0)
_AGENT_POLL_SECONDS = 5.0
# A refresh must end this long before the next capture, and is skipped when less remains.
_REFRESH_MARGIN = timedelta(seconds=60)
_LONG_STOP = timedelta(minutes=5)
_NOTICE_WAIT_SECONDS = 20.0
_NOTICE_RETRY_SECONDS = 300.0
# Notices are waited for only while the next capture is at least this far away.
_NOTICE_MARGIN = timedelta(seconds=120)
# Notices of a start that failed; they may be sent again after captures have worked.
_START_FAILURES = ("blocked", "failed", "recovery_failed", "setup_failed", "undecided")
_OPEN_ERROR = re.compile(r"JV(?:RT)?Open -\d+")
_MAX_CONSECUTIVE_FAILURES = 3
_SATURDAY = 5
_COMPLETED = "completed"
_NOT_RACE_DAY = "not_race_day"
_RUNNING = "running"

type Reporter = Callable[[CaptureReport], None]
type NoticeSender = Callable[[str], Future[bool]]


class RaceDayOperations(Protocol):
    """Reach the raw database and JV-Link for one automatic run."""

    def run_lock(self) -> AbstractContextManager[object]:
        """Reserve the raw database for the whole run."""

    def recover(self) -> int:
        """Finish interrupted captures and return their number."""

    def refresh(self, timeout_seconds: float) -> None:
        """Retrieve the latest raw race data."""

    def plans(self, race_date: date) -> tuple[CapturePlan, ...]:
        """Return the date's planned captures in time order, or none without races."""

    def pending(self, race_date: date) -> tuple[CapturePlan, ...]:
        """Return the captures without a final log record, at their announced times."""

    def is_late(self, plan: CapturePlan, at: datetime) -> bool:
        """Return whether the capture can no longer run at this time."""

    def capture(
        self, race_date: date, reporter: Reporter, max_consecutive_failures: int, resuming: bool
    ) -> RaceDayOddsRunResult:
        """Run the date's remaining captures until the end or a stop.

        With ``resuming``, one failure is a stop until a capture archives data.
        """

    def agent_running(self) -> bool:
        """Return whether the JV-Link agent process exists."""

    def status_counts(self, race_date: date) -> dict[tuple[str, int], dict[str, int]]:
        """Return the whole day's results by (kind, minutes before the start) and status."""


@dataclass
class _DayState:
    """Hold one day's progress across starts."""

    outcome: str = _RUNNING
    # Notice text by kind; a kind is sent once and stays until sent.
    unsent: dict[str, str] = field(default_factory=dict)
    sent: dict[str, str] = field(default_factory=dict)
    stops: list[dict[str, str | None]] = field(default_factory=list)
    counts: dict[str, dict[str, int]] = field(default_factory=dict)

    def announced(self, kind: str) -> bool:
        """Return whether the notice was created today, sent or not."""
        return kind in self.sent or kind in self.unsent

    @property
    def open_stop(self) -> dict[str, str | None] | None:
        """Return the stop that no archived capture has ended yet."""
        return self.stops[-1] if self.stops and self.stops[-1]["resumed_at"] is None else None

    def to_json(self) -> dict[str, object]:
        """Return the persisted form."""
        return {
            "outcome": self.outcome,
            "unsent": self.unsent,
            "sent": self.sent,
            "stops": self.stops,
            "counts": self.counts,
        }

    @classmethod
    def from_json(cls, value: dict[str, object] | None) -> _DayState | None:
        """Return the persisted state, or None when it is missing or not usable."""
        if value is None:
            return None
        outcome, stops, counts = value.get("outcome"), value.get("stops"), value.get("counts")
        unsent, sent = _text_map(value.get("unsent")), _text_map(value.get("sent"))
        if (
            outcome not in {_RUNNING, _COMPLETED, _NOT_RACE_DAY}
            or unsent is None
            or sent is None
            or not isinstance(stops, list)
            or not all(
                isinstance(stop, dict) and {"stopped_at", "reason", "resumed_at"} <= stop.keys()
                for stop in stops
            )
            or not isinstance(counts, dict)
        ):
            return None
        return cls(str(outcome), unsent, sent, stops, counts)


class RaceDayAutomation:
    """Run one start of the scheduled task with explicit clock and side effects."""

    def __init__(
        self,
        operations: RaceDayOperations,
        settings: RaceDayAutomationProfile,
        runtime_dir: Path,
        sender: NoticeSender,
        *,
        clock: Callable[[], datetime] | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._operations = operations
        self._settings = settings
        self._runtime_dir = runtime_dir
        self._sender = sender
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleeper = sleeper
        self._state = _DayState()
        self._state_path = runtime_dir
        self._sending: dict[str, tuple[str, Future[bool]]] = {}

    def run(self) -> int:
        """Return the exit code: 0 when nothing is left to do, 1 to be started again."""
        now = self._now()
        if not WINDOW_START <= now.time() < WINDOW_END:
            return 0
        with ExitStack() as held:
            try:
                held.enter_context(self._operations.run_lock())
            except RaceDayRunActive:
                # Another race-day run owns the day, its state and its notices.
                return 0
            except Exception as exc:
                # The retriever cannot be used, so no other run is active either.
                return self._run_day(now.date(), exc)
            return self._run_day(now.date())

    def _run_day(self, today: date, startup_error: Exception | None = None) -> int:
        self._state_path = self._runtime_dir / "race-day" / f"{today:%Y%m%d}.json"
        previous = _DayState.from_json(read_state(self._state_path))
        self._state = previous or _DayState()
        try:
            if self._state.outcome != _RUNNING:
                return 0
            if startup_error is not None:
                raise startup_error
            return self._run_unfinished_day(today)
        except Exception as exc:
            self._log("run failed", exc)
            self._notify(
                "failed",
                f"⚠️ {today:%m/%d} 取得の処理が想定外のエラーで止まりました ({type(exc).__name__})。"
                "5分ごとに再試行します。",
            )
            return 1
        finally:
            self._send_unsent()
            self._collect_sent(_NOTICE_WAIT_SECONDS)
            self._save()

    def _recover(self, today: date) -> int | None:
        """Return the number of interrupted captures, or None after announcing a failure."""
        try:
            return self._operations.recover()
        except AcquisitionBlocked as exc:
            self._log("recovery refused", exc)
            self._notify(
                "blocked",
                f"⚠️ {today:%m/%d} ほかの取得かParquetの出力が動いているか、途中で止まった"
                "historical-oddsの復旧が必要なため、始められません。"
                "5分ごとに再試行します。開催日なら確認してください。",
            )
            return None
        except JVLinkToSQLiteError as exc:
            self._log("recovery failed", exc)
            self._notify(
                "recovery_failed",
                f"⚠️ {today:%m/%d} 前の取得の後始末ができず、始められません。"
                "JVLinkToSQLiteが動いたままなら終了させてください。5分ごとに再試行します。",
            )
            return None

    def _run_unfinished_day(self, today: date) -> int:
        # Recovery comes first: an interrupted capture refuses every other step.
        interrupted = self._recover(today)
        if interrupted is None:
            return 1
        plans = self._operations.plans(today)
        cards_are_recent = self._refreshed_since(
            datetime.combine(today - timedelta(days=1), _RECENT_REFRESH_START, _JST)
        )
        old_cards = False
        if not plans or not cards_are_recent:
            old_cards = not self._refresh(today, bool(plans))
            # A refresh that was cut off may leave a journal that only a writer can undo.
            if old_cards and self._recover(today) is None:
                return 1
            plans = self._operations.plans(today)
        if not plans:
            # An earlier refresh of the day is no evidence once a later one has failed.
            if not old_cards:
                self._drop_unsent_start_failures()
                self._state.outcome = _NOT_RACE_DAY
                if today.weekday() >= _SATURDAY:
                    # JVLinkToSQLite prints only errors, so a silent failure looks like this.
                    self._notify(
                        "no_races",
                        f"❓ {today:%m/%d} 出馬表に今日のレースがないため、取得をしません。"
                        "開催日なら出馬表の更新に失敗しています。運用手順を見て、やり直してください。",
                    )
                return 0
            self._notify(
                "undecided",
                f"⚠️ {today:%m/%d} 出馬表を更新できず、開催日か判定できません。"
                "5分ごとに再試行します。開催日なら確認してください。",
            )
            return 1
        self._drop_unsent_start_failures()
        if self._state.open_stop is None and self._state.announced("start"):
            self._note_earlier_stop(today, interrupted)
        first, last = _jst(plans[0].planned_at), _jst(plans[-1].planned_at)
        races = len({plan.race_key.race_id for plan in plans})
        self._notify(
            "start",
            f"▶️ {today:%m/%d} オッズの取得を開始: {races}レース、{first:%H:%M}〜{last:%H:%M}"
            + (" (出馬表を更新できず、前の出馬表を使用)" if old_cards else ""),
        )
        return self._capture_until_done(today)

    def _capture_until_done(self, today: date) -> int:
        waits = self._settings.retry_wait_seconds
        stops_without_data = 0
        archived = False
        cause: str | None = None

        def report(capture: CaptureReport) -> None:
            nonlocal archived
            # The capture during which the agent dies may still archive its first DataSpec.
            if not capture.agent_down and any(
                result.status == "archived" for result in capture.results.values()
            ):
                archived = True
                self._end_stop(today)
                self._forget_start_failures()
            self._send_unsent()

        while True:
            if not self._wait_for_agent(today):
                self._begin_stop("JVLinkAgent is not running")
                self._notify_stopped(today, "JVLinkAgentが動いていません", None)
                return 1
            if cause is not None:
                # The wait after the stop may have made a due capture late.
                self._announce_lasting_stop(today, cause)
            self._settle_notices(today)
            archived = False
            # After a stop, the next capture alone shows whether data arrives again.
            resuming = self._state.open_stop is not None
            try:
                result = self._operations.capture(
                    today, report, _MAX_CONSECUTIVE_FAILURES, resuming
                )
            except RaceDayOddsSetupError as exc:
                self._log("setup failed", exc)
                self._notify(
                    "setup_failed", f"⚠️ {today:%m/%d} 取得の設定に誤りがあり、始められません。"
                )
                return 1
            except Exception as exc:
                # An unknown failure must not end the day: later captures cannot be repeated.
                self._log("capture run failed", exc)
                reason = type(exc).__name__
            else:
                if result.remaining == 0:
                    self._finish(today)
                    return 0
                reason = result.stop_reason or "some captures were not recorded"
            stops_without_data = 0 if archived else stops_without_data + 1
            self._begin_stop(reason)
            codes = sorted(set(_OPEN_ERROR.findall(reason)))
            cause = f"JV-Linkのエラー {'、'.join(codes)}" if codes else "取得に失敗しています"
            if stops_without_data > len(waits):
                self._notify_stopped(today, cause, None)
                return 1
            self._announce_lasting_stop(today, cause)
            self._save()
            self._sleeper(waits[max(stops_without_data, 1) - 1])

    def _wait_for_agent(self, today: date) -> bool:
        """Wait for the agent process; an unknown state never delays a capture."""
        waited = 0.0
        while self._next_capture(today) is not None:
            try:
                if self._operations.agent_running():
                    return True
            except ProcessInspectionError as exc:
                self._log("JVLinkAgent state unknown", exc)
                return True
            if waited >= self._settings.agent_wait_seconds:
                return False
            self._sleeper(_AGENT_POLL_SECONDS)
            waited += _AGENT_POLL_SECONDS
        # Only late captures are left; recording them does not need JV-Link.
        return True

    def _refresh(self, today: date, has_cards: bool) -> bool:
        limit = timedelta(seconds=self._settings.refresh_timeout_seconds)
        if has_cards:
            upcoming = self._next_capture(today)
            if upcoming is None:
                return False
            limit = min(limit, upcoming - self._now() - _REFRESH_MARGIN)
            if limit < _REFRESH_MARGIN:
                return False
        started_at = self._now()
        try:
            self._operations.refresh(limit.total_seconds())
        except (
            AcquisitionBlocked,
            JVLinkToSQLiteError,
            OSError,
            ValueError,
            ET.ParseError,
            SQLiteError,
        ) as exc:
            self._log("race card refresh failed", exc)
            return False
        # Only a retrieval that JV-Link confirmed is recorded.
        return self._refreshed_since(started_at)

    def _refreshed_since(self, start: datetime) -> bool:
        record: RefreshRecord | None = read_refresh(self._runtime_dir)
        return record is not None and record.started_at >= start

    def _next_capture(self, today: date) -> datetime | None:
        """Return the next planned time, or None when there is none or it is unknown.

        The time has already passed when a capture is due but not late yet: such a capture
        still runs, so nothing may make it wait. Without a known time nothing waits either,
        so a read error never delays a capture.
        """
        now = self._now()
        try:
            pending = self._operations.pending(today)
        except (OSError, SQLiteError) as exc:
            self._log("next capture unknown", exc)
            return None
        return next(
            (_jst(plan.planned_at) for plan in pending if not self._operations.is_late(plan, now)),
            None,
        )

    def _note_earlier_stop(self, today: date, interrupted: int) -> None:
        """Record what an earlier start of the day lost when it was killed, if anything."""
        now = self._now()
        missed = [
            plan.planned_at
            for plan in self._operations.pending(today)
            if self._operations.is_late(plan, now)
        ]
        if missed:
            self._begin_stop("an earlier start ended before these captures", _jst(min(missed)))
        elif interrupted:
            self._begin_stop("an earlier start ended during a capture", now)

    def _begin_stop(self, reason: str, stopped_at: datetime | None = None) -> None:
        print(f"race-day run stopped: {reason}", file=sys.stderr)
        if self._state.open_stop is None:
            # A late "resumed" would now say the opposite of the truth.
            self._state.unsent.pop("resumed", None)
            self._state.stops.append(
                {
                    "stopped_at": (stopped_at or self._now()).isoformat(),
                    "reason": reason,
                    "resumed_at": None,
                }
            )

    def _stop_lasts(self, upcoming: datetime | None) -> bool:
        """Return whether the open stop is long, or no capture can end it in time."""
        stop = self._state.open_stop
        if stop is None:
            return False
        earliest_end = max(self._now(), upcoming or self._now())
        return earliest_end - datetime.fromisoformat(str(stop["stopped_at"])) >= _LONG_STOP

    def _announce_lasting_stop(self, today: date, cause: str) -> None:
        upcoming = self._next_capture(today)
        if self._stop_lasts(upcoming):
            self._notify_stopped(today, cause, upcoming)

    def _notify_stopped(self, today: date, cause: str, upcoming: datetime | None) -> None:
        retry = f"次の取得は{upcoming:%H:%M}です。" if upcoming else "5分ごとに再試行します。"
        self._notify(
            "stopped",
            f"🛑 {today:%m/%d} オッズの取得が止まっています: {cause}。"
            "サービスJVLinkAgentを確認し、直らなければPCを再起動してください。" + retry,
        )

    def _end_stop(self, today: date) -> None:
        stop = self._state.open_stop
        if stop is None:
            return
        resumed_at = self._now()
        stop["resumed_at"] = resumed_at.isoformat()
        self._collect_sent(0.0)
        announced = "stopped" in self._state.sent or "stopped" in self._sending
        # A stop that nobody heard of needs no notice now; a later stop is announced again.
        for notices in (self._state.unsent, self._state.sent):
            notices.pop("stopped", None)
        if announced:
            self._state.sent.pop("resumed", None)
            self._notify("resumed", f"✅ {today:%m/%d} {resumed_at:%H:%M} 取得を再開しました。")
        self._save()

    def _drop_unsent_start_failures(self) -> None:
        """Forget the undelivered notices of earlier starts whose failure is now solved."""
        for kind in _START_FAILURES:
            self._state.unsent.pop(kind, None)

    def _forget_start_failures(self) -> None:
        """Allow the notices of a failed start again, now that captures have worked."""
        notices = (self._state.sent, self._state.unsent)
        if any(kind in kinds for kinds in notices for kind in _START_FAILURES):
            for kinds in notices:
                for kind in _START_FAILURES:
                    kinds.pop(kind, None)
            self._save()

    def _finish(self, today: date) -> None:
        counts = self._operations.status_counts(today)
        self._state.counts = {
            f"{kind}-{minutes}m": statuses for (kind, minutes), statuses in counts.items()
        }
        self._state.outcome = _COMPLETED
        lines = [f"🏁 {today:%m/%d} オッズの取得を終了 (DataSpec単位の件数)"]
        for (kind, minutes), statuses in counts.items():
            label = "予測用" if kind == "prediction" else "全券種"
            total = sum(statuses.values())
            others = "、".join(
                f"{status} {count}" for status, count in statuses.items() if status != "archived"
            )
            lines.append(
                f"{label} {minutes}分前: 保存{statuses.get('archived', 0)}/{total}"
                + (f" ({others})" if others else "")
            )
        recovered = [stop for stop in self._state.stops if stop["resumed_at"] is not None]
        if self._state.stops:
            seconds = sum(
                (
                    datetime.fromisoformat(str(stop["resumed_at"]))
                    - datetime.fromisoformat(str(stop["stopped_at"]))
                ).total_seconds()
                for stop in recovered
            )
            lines.append(
                f"停止{len(self._state.stops)}回、うち復旧{len(recovered)}回"
                f" (復旧までの合計{seconds / 60:.0f}分)"
            )
        self._notify("finished", "\n".join(lines))

    def _notify(self, kind: str, text: str) -> None:
        """Queue one notice per kind and day; a lost notice is sent again later."""
        print(f"race-day notice: {kind}", file=sys.stderr)
        if self._state.announced(kind):
            return
        self._state.unsent[kind] = text
        self._send_unsent()
        # A start that is killed later must still know what it announced.
        self._save()

    def _settle_notices(self, today: date) -> None:
        """Wait for, and repeat, unsent notices while no capture is near."""
        while self._state.unsent:
            upcoming = self._next_capture(today)
            if upcoming is None or upcoming - self._now() < _NOTICE_MARGIN:
                return
            self._send_unsent()
            self._collect_sent(_NOTICE_WAIT_SECONDS)
            left = upcoming - self._now() - _NOTICE_MARGIN
            if not self._state.unsent or left < timedelta(seconds=_NOTICE_RETRY_SECONDS):
                return
            self._sleeper(_NOTICE_RETRY_SECONDS)

    def _send_unsent(self) -> None:
        """Start the unsent notices without waiting, so that no capture is delayed."""
        self._collect_sent(0.0)
        for kind, text in self._state.unsent.items():
            if kind not in self._sending:
                self._sending[kind] = (text, self._sender(text))

    def _collect_sent(self, wait_seconds: float) -> None:
        changed = False
        deadline = time.monotonic() + wait_seconds
        for kind, (text, future) in list(self._sending.items()):
            try:
                sent = future.result(timeout=max(0.0, deadline - time.monotonic()))
            except FutureTimeoutError:
                continue
            except Exception as exc:
                # The message may contain the destination, so only the type is shown.
                print(f"race-day notice {kind} failed: {type(exc).__name__}", file=sys.stderr)
                sent = False
            del self._sending[kind]
            if sent and self._state.unsent.get(kind) == text:
                del self._state.unsent[kind]
                self._state.sent[kind] = self._now().isoformat()
                changed = True
        if changed:
            self._save()

    def _save(self) -> None:
        try:
            write_state(self._state_path, self._state.to_json())
        except OSError as exc:
            print(f"race-day state not saved: {exc}", file=sys.stderr)

    def _log(self, message: str, error: BaseException) -> None:
        print(f"race-day {message}: {error}", file=sys.stderr)
        traceback.print_exception(error, file=sys.stderr)

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None:
            raise ValueError("race-day automation clock must be timezone-aware")
        return _jst(value)


def _jst(value: datetime) -> datetime:
    return value.astimezone(_JST)


def _text_map(value: object) -> dict[str, str] | None:
    if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
        return None
    return value
