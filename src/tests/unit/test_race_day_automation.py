"""Tests for the decisions, recovery and notices of one automatic race-day run."""

import json
import sqlite3
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from domain.race_key import RaceKey
from jra_van_retriever.acquisition.acquisition_lock import AcquisitionBlocked, RaceDayRunActive
from jra_van_retriever.acquisition.jvlink_runner import JVLinkToSQLiteError
from jra_van_retriever.acquisition.odds_archive import CaptureResult
from jra_van_retriever.acquisition.windows_process import ProcessInspectionError
from jra_van_retriever.config.profiles import RaceDayAutomationProfile
from jra_van_retriever.progress.race_day_state import RefreshRecord, write_refresh
from jra_van_retriever.workflows.race_day_automation import RaceDayAutomation
from jra_van_retriever.workflows.race_day_odds import (
    CaptureReport,
    RaceDayOddsRunResult,
    RaceDayOddsSetupError,
)
from jra_van_retriever.workflows.race_day_odds_plan import CapturePlan

JST = ZoneInfo("Asia/Tokyo")
TODAY = date(2026, 12, 26)
AGENT_DOWN = "JV-Link returned 0B31 JVRTOpen -303; the JVLinkAgent service may have stopped"


def _at(hour: int, minute: int = 0, day: int = 26) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=JST)


def _plan(race: str, hour: int, minute: int, offset: int) -> CapturePlan:
    start = _at(hour, minute)
    return CapturePlan(
        RaceKey(TODAY, "06", "05", "08", race),
        start,
        offset,
        (start - timedelta(minutes=offset)).astimezone(UTC),
    )


PLANS = (_plan("01", 9, 45, 30), _plan("01", 9, 45, 2), _plan("12", 16, 25, 2))


def _report(status: str) -> CaptureReport:
    """Return one capture; ``agent-down`` archived 0B31 before the agent stopped."""
    if status == "agent-down":
        results = {
            "0B31": CaptureResult("archived", "reason"),
            "0B32": CaptureResult("failed", "jvlink_error"),
        }
        return CaptureReport("id", PLANS[0].race_key, 30, results, agent_down=True)
    return CaptureReport("id", PLANS[0].race_key, 30, {"0B31": CaptureResult(status, "reason")})


class World:
    """Play the machine, JV-Link and the notice service for one or more starts."""

    def __init__(self, runtime: Path, now: datetime) -> None:
        self.runtime = runtime
        self.today = TODAY
        self.now = now
        self.sleeps: list[float] = []
        self.calls: list[str] = []
        self.locked_by_other = False
        self.lock_error: Exception | None = None
        # Each read of the remaining captures pops the next error, if any.
        self.pending_errors: list[Exception | None] = []
        # Captures planned until this time have a final log record.
        self.finished_until: datetime | None = None
        self.recover_error: Exception | None = None
        self.refresh_error: Exception | None = None
        self.refresh_limits: list[float] = []
        self.current_plans: tuple[CapturePlan, ...] = PLANS
        self.plans_after_refresh: tuple[CapturePlan, ...] | None = None
        # Each agent check pops the next answer; the last one repeats.
        self.agent: list[bool | Exception] = [True]
        # Each capture run pops (minutes, reported statuses, outcome).
        self.runs: list[tuple[int, list[str], RaceDayOddsRunResult | BaseException]] = []
        self.failure_limits: list[int] = []
        self.notices: list[str] = []
        self.notice_answers: list[bool | Exception | None] = []

    # Operations -------------------------------------------------------------
    @contextmanager
    def _lock(self) -> Iterator[None]:
        if self.locked_by_other:
            raise RaceDayRunActive
        if self.lock_error is not None:
            raise self.lock_error
        yield

    def run_lock(self) -> object:
        return self._lock()

    def recover(self) -> int:
        self.calls.append("recover")
        if self.recover_error is not None:
            raise self.recover_error
        return 0

    def refresh(self, timeout_seconds: float) -> None:
        self.calls.append("refresh")
        self.refresh_limits.append(timeout_seconds)
        started = self.now
        self.now += timedelta(minutes=2)
        if self.refresh_error is not None:
            raise self.refresh_error
        write_refresh(self.runtime, RefreshRecord(started, self.now))
        if self.plans_after_refresh is not None:
            self.current_plans = self.plans_after_refresh

    def plans(self, race_date: date) -> tuple[CapturePlan, ...]:
        assert race_date == self.today
        return self.current_plans

    def pending(self, race_date: date) -> tuple[CapturePlan, ...]:
        assert race_date == self.today
        error = self.pending_errors.pop(0) if self.pending_errors else None
        if error is not None:
            raise error
        done = self.finished_until
        return tuple(plan for plan in self.current_plans if done is None or plan.planned_at > done)

    def is_late(self, plan: CapturePlan, at: datetime) -> bool:
        return at > plan.planned_at + timedelta(seconds=60)

    def capture(
        self,
        race_date: date,
        reporter: Callable[[CaptureReport], None],
        max_consecutive_failures: int,
        resuming: bool,
    ) -> RaceDayOddsRunResult:
        assert race_date == self.today
        self.calls.append("capture")
        self.failure_limits.append(1 if resuming else max_consecutive_failures)
        minutes, statuses, outcome = self.runs.pop(0)
        self.now += timedelta(minutes=minutes)
        self.finished_until = self.now
        for status in statuses:
            reporter(_report(status))
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def agent_running(self) -> bool:
        answer = self.agent.pop(0) if len(self.agent) > 1 else self.agent[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def status_counts(self, race_date: date) -> dict[tuple[str, int], dict[str, int]]:
        assert race_date == self.today
        return {
            ("capture", 30): {"archived": 138, "failed": 6},
            ("prediction", 5): {"archived": 48},
        }

    # Notices and time -------------------------------------------------------
    def send(self, text: str) -> "Future[bool]":
        self.notices.append(text)
        future: Future[bool] = Future()
        answer = self.notice_answers.pop(0) if self.notice_answers else True
        if isinstance(answer, Exception):
            future.set_exception(answer)
        elif answer is not None:
            future.set_result(answer)
        return future

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)

    def start(self) -> int:
        return RaceDayAutomation(
            self,  # type: ignore[arg-type]
            RaceDayAutomationProfile(5400, 180, (5, 30, 60), Path("unused")),
            self.runtime,
            self.send,
            clock=lambda: self.now.astimezone(UTC),
            sleeper=self.sleep,
        ).run()

    # Observations -----------------------------------------------------------
    def state(self) -> dict[str, object]:
        path = self.runtime / "race-day" / f"{self.today:%Y%m%d}.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(value, dict)
        return value

    def stops(self) -> list[dict[str, object]]:
        value = self.state()["stops"]
        assert isinstance(value, list)
        return value

    def refreshed_at(self, started: datetime) -> None:
        write_refresh(self.runtime, RefreshRecord(started, started + timedelta(minutes=1)))

    def capture_times(self) -> list[str]:
        """Record when each capture run starts, from now on."""
        times: list[str] = []
        capture = self.capture

        def timed(*args: object) -> RaceDayOddsRunResult:
            times.append(f"{self.now:%H:%M:%S}")
            return capture(*args)  # type: ignore[arg-type]

        self.capture = timed  # type: ignore[method-assign, assignment]
        return times

    def kinds(self) -> str:
        return "".join(text[0] for text in self.notices)


DONE = RaceDayOddsRunResult((), {}, None, 0)
STOPPED = RaceDayOddsRunResult((), {}, AGENT_DOWN, 2)


@pytest.fixture
def world(tmp_path: Path) -> World:
    value = World(tmp_path, _at(6))
    value.refreshed_at(_at(19, 43, day=25))
    return value


def test_a_race_day_runs_to_the_end_without_a_date_argument(world: World) -> None:
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.calls == ["recover", "capture"]
    assert world.failure_limits == [3]
    assert world.state()["outcome"] == "completed"
    assert world.state()["counts"] == {
        "capture-30m": {"archived": 138, "failed": 6},
        "prediction-5m": {"archived": 48},
    }
    assert world.notices[0] == "▶️ 12/26 オッズの取得を開始: 2レース、09:15〜16:23"
    assert world.notices[1].splitlines() == [
        "🏁 12/26 オッズの取得を終了 (DataSpec単位の件数)",
        "全券種 30分前: 保存138/144 (failed 6)",
        "予測用 5分前: 保存48/48",
    ]


@pytest.mark.parametrize("now", [_at(5, 59), _at(19, 0), _at(23, 30)])
def test_nothing_happens_outside_the_daily_window(world: World, now: datetime) -> None:
    world.now = now

    assert world.start() == 0

    assert world.calls == []
    assert not (world.runtime / "race-day" / "20261226.json").exists()


def test_the_window_and_the_date_use_japanese_time(world: World) -> None:
    # 21:30 UTC on December 25 is already the race day in Japan.
    world.now = datetime(2026, 12, 25, 21, 30, tzinfo=UTC)
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.state()["outcome"] == "completed"


def test_a_second_run_leaves_the_day_to_the_first(world: World) -> None:
    world.locked_by_other = True

    assert world.start() == 0

    assert world.calls == []
    assert world.notices == []
    assert not (world.runtime / "race-day" / "20261226.json").exists()


@pytest.mark.parametrize("cards_known", [True, False])
def test_old_cards_are_refreshed_before_the_day_is_judged(world: World, cards_known: bool) -> None:
    world.refreshed_at(_at(16, 59, day=25))
    world.current_plans = PLANS if cards_known else ()
    world.plans_after_refresh = PLANS
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.calls == ["recover", "refresh", "capture"]
    assert world.refresh_limits == [5400]
    assert "前の出馬表" not in world.notices[0]


def test_a_refresh_leaves_time_for_the_next_capture(world: World) -> None:
    world.refreshed_at(_at(12, day=25))
    world.now = _at(9, 5)
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0

    # The first capture is at 09:15 and the refresh must end one minute earlier.
    assert world.refresh_limits == [9 * 60]


def test_known_cards_are_used_when_no_time_is_left_to_refresh(world: World) -> None:
    world.refreshed_at(_at(12, day=25))
    world.now = _at(9, 14)
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.calls == ["recover", "recover", "capture"]
    assert world.notices[0].endswith("(出馬表を更新できず、前の出馬表を使用)")


def test_a_refresh_that_jvlink_did_not_confirm_is_a_failed_refresh(world: World) -> None:
    world.current_plans = ()
    world.refreshed_at(_at(12, day=25))
    # The command ended normally but recorded nothing, for example after JVOpen -303.
    world.refresh = lambda timeout_seconds: None  # type: ignore[method-assign]

    assert world.start() == 1

    assert world.state()["outcome"] == "running"
    assert "開催日か判定できません" in world.notices[0]


def test_a_refresh_that_leaves_a_process_behind_does_not_start_captures(world: World) -> None:
    world.refreshed_at(_at(12, day=25))
    answers: list[Exception | None] = [None, JVLinkToSQLiteError("JVLinkToSQLite is still running")]

    def recover() -> int:
        world.calls.append("recover")
        error = answers.pop(0)
        if error is not None:
            raise error
        return 0

    world.recover = recover  # type: ignore[method-assign]
    world.refresh_error = JVLinkToSQLiteError("timed out")

    assert world.start() == 1

    assert world.calls == ["recover", "refresh", "recover"]
    assert "後始末" in world.notices[0]


def test_a_retriever_that_cannot_be_built_is_announced_once(world: World) -> None:
    world.lock_error = FileNotFoundError("C:/JVLinkToSQLite/JVLinkToSQLite.exe")

    assert world.start() == 1
    assert world.start() == 1

    assert world.calls == []
    assert len(world.notices) == 1
    assert "想定外のエラーで止まりました (FileNotFoundError)" in world.notices[0]

    world.lock_error = None
    world.runs = [(600, ["archived"], DONE)]
    assert world.start() == 0
    assert world.state()["stops"] == []


def test_a_due_capture_waits_for_no_notice(world: World) -> None:
    # The run starts two seconds after the first planned time, while no notice can be sent.
    world.now = _at(9, 15) + timedelta(seconds=2)
    world.notice_answers = [False] * 20
    world.runs = [(600, ["archived"], DONE)]
    times = world.capture_times()

    assert world.start() == 0

    assert times == ["09:15:02"]
    assert world.sleeps == []


def test_a_due_capture_waits_for_no_refresh(world: World) -> None:
    world.refreshed_at(_at(12, day=25))
    world.now = _at(9, 15) + timedelta(seconds=2)
    world.runs = [(600, ["archived"], DONE)]
    times = world.capture_times()

    assert world.start() == 0

    assert world.refresh_limits == []
    assert times == ["09:15:02"]
    assert world.notices[0].endswith("(出馬表を更新できず、前の出馬表を使用)")


@pytest.mark.parametrize("delivered", [True, False])
def test_a_stop_does_not_hold_up_a_capture_due_at_the_same_time(
    world: World, delivered: bool
) -> None:
    second = _plan("02", 9, 25, 10)
    world.current_plans = (PLANS[0], second, *PLANS[1:])
    world.now = _at(9, 15) + timedelta(seconds=2)
    world.notice_answers = [] if delivered else [False] * 20
    world.runs = [(0, ["agent-down"], STOPPED), (600, ["archived"], DONE)]
    capture = world.capture

    def first_only(*args: object) -> RaceDayOddsRunResult:
        result = capture(*args)  # type: ignore[arg-type]
        # The first run ends after one capture; the second one stays due.
        world.current_plans, world.finished_until = (second, *PLANS[1:]), None
        return result

    world.capture = first_only  # type: ignore[method-assign, assignment]
    times = world.capture_times()

    assert world.start() == 0

    assert times == ["09:15:02", "09:15:07"]
    # The stop can end at once, so nobody is asked to check the service.
    assert "🛑" not in world.kinds()


def test_a_restart_within_the_tolerance_has_lost_nothing(world: World) -> None:
    world.now = _at(9)
    world.runs = [(0, [], KeyboardInterrupt())]
    with pytest.raises(KeyboardInterrupt):
        world.start()

    world.finished_until = None
    world.now = _at(9, 15) + timedelta(seconds=60)
    world.runs = [(600, ["archived"], DONE)]
    assert world.start() == 0

    assert world.stops() == []


@pytest.mark.parametrize("plans", [(), PLANS], ids=["no races", "races"])
def test_a_solved_start_failure_is_not_announced_afterwards(
    world: World, plans: tuple[CapturePlan, ...]
) -> None:
    world.today = date(2026, 12, 25)
    world.now = _at(6, day=25)
    world.refreshed_at(_at(12, day=24))
    world.current_plans = ()
    world.refresh_error = JVLinkToSQLiteError("no network")
    world.notice_answers = [OSError("no network")] * 2
    assert world.start() == 1
    assert world.state()["unsent"] != {}

    world.notices.clear()
    world.now += timedelta(minutes=5)
    world.refresh_error, world.notice_answers = None, []
    world.plans_after_refresh = plans
    world.runs = [(1200, ["archived"], DONE)]
    assert world.start() == 0

    assert world.kinds() == ("▶🏁" if plans else "")
    assert world.state()["unsent"] == {}


@pytest.mark.parametrize("day", [26, 27], ids=["Saturday", "Sunday"])
def test_a_weekend_without_races_is_announced_once(world: World, day: int) -> None:
    world.today = date(2026, 12, day)
    world.now = _at(6, day=day)
    world.current_plans = ()

    assert world.start() == 0
    assert world.start() == 0

    assert world.calls == ["recover", "refresh"]
    assert len(world.notices) == 1
    assert "出馬表に今日のレースがない" in world.notices[0]
    assert world.state()["outcome"] == "not_race_day"


def test_a_weekday_without_races_is_silent_and_final(world: World) -> None:
    world.today = date(2026, 12, 25)
    world.now = _at(6, day=25)
    world.refreshed_at(_at(19, 43, day=24))
    world.current_plans = ()

    assert world.start() == 0
    assert world.start() == 0

    # Last night's success is not enough: late cards would be missed.
    assert world.calls == ["recover", "refresh"]
    assert world.notices == []
    assert world.state()["outcome"] == "not_race_day"


def test_an_earlier_refresh_does_not_decide_the_day_after_a_failed_one(world: World) -> None:
    world.today = date(2026, 12, 25)
    world.now = _at(6, day=25)
    world.current_plans = ()
    assert world.start() == 0
    assert world.state()["outcome"] == "not_race_day"

    # The runbook's way to judge the day again; now the refresh fails visibly.
    (world.runtime / "race-day" / "20261225.json").unlink()
    world.now += timedelta(minutes=5)
    world.refresh_error = JVLinkToSQLiteError("timed out")

    assert world.start() == 1

    assert world.state()["outcome"] == "running"
    assert "開催日か判定できません" in world.notices[-1]


@pytest.mark.parametrize(
    "error",
    [
        AcquisitionBlocked("another process"),
        OSError("disk"),
        ValueError("setting"),
        ET.ParseError("setting"),
        sqlite3.OperationalError("database is locked"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_any_failed_refresh_with_known_cards_still_captures(world: World, error: Exception) -> None:
    world.refreshed_at(_at(12, day=25))
    world.refresh_error = error
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.calls == ["recover", "refresh", "recover", "capture"]
    assert world.kinds() == "▶🏁"


def test_a_failed_refresh_without_cards_is_never_a_day_without_races(world: World) -> None:
    world.current_plans = ()
    world.refresh_error = JVLinkToSQLiteError("timed out")

    assert world.start() == 1
    world.now += timedelta(minutes=5)
    assert world.start() == 1

    assert world.state()["outcome"] == "running"
    assert len(world.notices) == 1
    assert "開催日か判定できません" in world.notices[0]

    world.now += timedelta(minutes=5)
    world.refresh_error = None
    world.plans_after_refresh = PLANS
    world.runs = [(600, ["archived"], DONE)]
    assert world.start() == 0
    assert world.state()["outcome"] == "completed"
    assert world.state()["stops"] == []


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (AcquisitionBlocked("another process"), "ほかの取得かParquetの出力"),
        (JVLinkToSQLiteError("JVLinkToSQLite is still running"), "後始末"),
        (OSError("C:/Users/someone/race.db"), "想定外のエラーで止まりました (OSError)"),
    ],
)
def test_a_run_that_cannot_start_is_announced_once_and_retried(
    world: World, error: Exception, text: str
) -> None:
    world.recover_error = error

    assert world.start() == 1
    assert world.start() == 1

    assert world.calls == ["recover", "recover"]
    assert len(world.notices) == 1
    assert text in world.notices[0]
    assert "C:/Users" not in world.notices[0]


def test_a_short_stop_is_recovered_without_a_notice(world: World) -> None:
    world.now = _at(9)
    # The next capture, at 09:17, can end the stop within five minutes.
    world.current_plans = (PLANS[0], _plan("02", 9, 19, 2), *PLANS[1:])
    world.agent = [True, False, False, True]
    world.runs = [(15, ["failed"], STOPPED), (400, ["skipped_late", "archived"], DONE)]

    assert world.start() == 0

    assert world.calls.count("capture") == 2
    assert world.sleeps == [5, 5, 5]
    assert world.kinds() == "▶🏁"
    (stop,) = world.stops()
    assert stop["reason"] == AGENT_DOWN
    assert stop["resumed_at"] is not None
    assert "停止1回、うち復旧1回" in world.notices[-1]


@pytest.mark.parametrize(
    "outcome",
    [
        STOPPED,
        RaceDayOddsRunResult((), {}, "3 captures in a row returned no data", 2),
        RaceDayOddsRunResult((), {}, None, 1),
        JVLinkToSQLiteError("JVLinkToSQLite is still running"),
        RuntimeError("C:/Users/someone"),
    ],
)
def test_every_kind_of_stop_continues_with_the_remaining_captures(
    world: World, outcome: RaceDayOddsRunResult | BaseException
) -> None:
    world.runs = [(1, [], outcome), (600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.calls == ["recover", "capture", "capture"]
    assert world.state()["outcome"] == "completed"
    assert all("C:/Users" not in text for text in world.notices)


def test_stops_without_data_give_up_after_the_configured_waits(world: World) -> None:
    world.runs = [(0, ["failed"], STOPPED)] * 4

    assert world.start() == 1

    assert world.sleeps == [5, 30, 60]
    # Once stopped, a single capture shows whether data arrives again.
    assert world.failure_limits == [3, 1, 1, 1]
    assert world.kinds() == "▶🛑"
    assert "止まっています: JV-Linkのエラー JVRTOpen -303。" in world.notices[-1]
    assert "may have stopped" not in world.notices[-1]
    assert world.state()["outcome"] == "running"


def test_a_stop_is_announced_at_once_when_the_next_capture_is_far(world: World) -> None:
    world.now = _at(9)
    heard: list[datetime] = []
    send = world.send

    def record(text: str) -> "Future[bool]":
        if text.startswith("🛑"):
            heard.append(world.now)
        return send(text)

    world.send = record  # type: ignore[method-assign]
    world.runs = [(15, ["failed"], STOPPED), (400, ["archived"], DONE)]

    assert world.start() == 0

    assert heard == [_at(9, 15)]
    assert "次の取得は09:43です。" in world.notices[1]


def test_failures_without_a_code_are_announced_without_internal_text(world: World) -> None:
    world.runs = [
        (
            1,
            ["failed"] * 3,
            RaceDayOddsRunResult((), {}, "3 captures in a row returned no data", 2),
        ),
        (600, ["archived"], DONE),
    ]

    assert world.start() == 0

    assert "止まっています: 取得に失敗しています。" in world.notices[1]


def test_data_archived_while_the_agent_dies_is_not_a_recovery(world: World) -> None:
    world.runs = [(0, ["agent-down"], STOPPED)] * 4

    assert world.start() == 1

    assert world.kinds() == "▶🛑"
    (stop,) = world.stops()
    assert stop["resumed_at"] is None


@pytest.mark.parametrize(("second", "announced"), [(0, True), (1, False)])
def test_a_stop_is_announced_when_the_next_capture_is_five_minutes_away(
    world: World, second: int, announced: bool
) -> None:
    world.current_plans = (PLANS[0], _plan("02", 9, 30, 10), *PLANS[1:])
    world.now = _at(9, 15) + timedelta(seconds=second)
    world.runs = [(0, ["failed"], STOPPED), (600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.kinds() == ("▶🛑✅🏁" if announced else "▶🏁")


def test_a_stop_is_announced_when_the_retry_wait_makes_a_due_capture_late(world: World) -> None:
    second = _plan("02", 9, 25, 10)
    world.current_plans = (PLANS[0], second, *PLANS[1:])
    # Two seconds are left for the second capture of 09:15; the retry waits for five.
    world.now = _at(9, 15) + timedelta(seconds=58)
    world.runs = [(0, ["failed"], STOPPED), (600, ["archived"], DONE)]
    capture = world.capture
    heard: list[str] = []

    def first_only(*args: object) -> RaceDayOddsRunResult:
        heard.append(world.kinds())
        result = capture(*args)  # type: ignore[arg-type]
        world.current_plans, world.finished_until = (second, *PLANS[1:]), None
        return result

    world.capture = first_only  # type: ignore[method-assign, assignment]

    assert world.start() == 0

    # The next capture is at 09:43, so the notice does not wait for its failure.
    assert heard == ["▶", "▶🛑"]


def test_a_killed_run_leaves_its_notice_and_its_stop_on_disk(world: World) -> None:
    world.now = _at(9, 14)
    world.current_plans = (PLANS[0], _plan("02", 9, 28, 10), *PLANS[1:])
    world.notice_answers = [False] * 20
    world.runs = [(1, ["failed"], STOPPED), (600, ["archived"], DONE)]
    capture, sleep = world.capture, world.sleep
    unsent: list[object] = []
    stops: list[object] = []

    def capturing(*args: object) -> RaceDayOddsRunResult:
        # The run treats an exception here as a failed capture, so a missing file is a value.
        saved = (world.runtime / "race-day" / "20261226.json").exists()
        unsent.append(world.state()["unsent"] if saved else None)
        return capture(*args)  # type: ignore[arg-type]

    def sleeping(seconds: float) -> None:
        stops.append(world.stops())
        sleep(seconds)

    world.capture = capturing  # type: ignore[method-assign, assignment]
    world.sleep = sleeping  # type: ignore[method-assign]

    assert world.start() == 0

    # Read while the run was capturing or waiting: a kill at that time loses neither.
    assert isinstance(unsent[0], dict)
    assert list(unsent[0]) == ["start"]
    assert isinstance(stops[0], list)
    assert [stop["resumed_at"] for stop in stops[0]] == [None]


def test_a_long_stop_is_announced_before_the_run_gives_up(world: World) -> None:
    world.now = _at(9)
    world.runs = [
        (15, ["failed"], STOPPED),
        (20, ["failed"], STOPPED),
        (300, ["archived"], DONE),
    ]

    assert world.start() == 0

    assert world.kinds() == "▶🛑✅🏁"


def test_a_missing_agent_is_announced_once_until_captures_resume(world: World) -> None:
    world.agent = [False]

    assert world.start() == 1
    assert sum(world.sleeps) == 180
    assert "capture" not in world.calls
    world.now += timedelta(minutes=5)
    assert world.start() == 1
    assert world.kinds() == "▶🛑"

    # The service is back, stops again later in the day and never returns.
    world.agent = [True, False]
    world.now = _at(10)
    world.runs = [(60, ["archived", "failed"], STOPPED)]
    assert world.start() == 1

    assert world.kinds() == "▶🛑✅🛑"
    assert [stop["resumed_at"] is not None for stop in world.stops()] == [True, False]


def test_a_late_resume_notice_is_dropped_when_captures_stop_again(world: World) -> None:
    world.now = _at(9)
    send = world.send

    def flaky(text: str) -> "Future[bool]":
        # The resume notice is lost until the second stop has been announced.
        lost = text.startswith("✅") and world.kinds().count("🛑") < 2
        world.notice_answers = [not lost]
        return send(text)

    world.send = flaky  # type: ignore[method-assign]
    world.runs = [
        (15, ["failed"], STOPPED),
        # Resumed at 09:20 and stopped again at once.
        (5, ["archived", "failed"], STOPPED),
        (400, ["failed"], RaceDayOddsRunResult((), {}, AGENT_DOWN, 0)),
    ]

    assert world.start() == 0

    assert "✅" in world.kinds()
    assert world.kinds().endswith("🛑🏁")
    assert world.state()["unsent"] == {}


def test_a_read_error_between_captures_neither_ends_nor_delays_the_run(world: World) -> None:
    world.now = _at(9)
    locked = sqlite3.OperationalError("database is locked")
    # The first read, before the first capture, works; the next two, after the stop, fail.
    world.pending_errors = [None, locked, locked]
    world.runs = [(1, ["failed"], STOPPED), (400, ["archived"], DONE)]

    assert world.start() == 0

    assert world.calls == ["recover", "capture", "capture"]
    assert "⚠" not in world.kinds()
    assert world.sleeps == [5]


def test_a_failure_after_working_captures_is_announced_again(world: World) -> None:
    world.recover_error = OSError("first")
    assert world.start() == 1
    world.recover_error = None
    world.now = _at(9)
    world.runs = [(60, ["archived"], KeyboardInterrupt())]
    with pytest.raises(KeyboardInterrupt):
        world.start()

    world.recover_error = OSError("second")
    assert world.start() == 1
    assert world.start() == 1

    assert world.kinds() == "⚠▶⚠"


def test_an_unknown_agent_state_does_not_delay_captures(world: World) -> None:
    world.agent = [ProcessInspectionError("tasklist failed")]
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.sleeps == []


def test_a_day_that_never_recovers_still_ends_with_a_full_record(world: World) -> None:
    world.agent = [False]
    world.now = _at(16, 19)
    assert world.start() == 1

    world.now = _at(16, 26)
    world.runs = [(0, ["skipped_late"], DONE)]
    assert world.start() == 0

    assert world.state()["outcome"] == "completed"
    assert "停止1回、うち復旧0回" in world.notices[-1]


def test_a_setup_error_is_announced_and_not_repeated_in_the_same_start(world: World) -> None:
    world.runs = [(0, [], RaceDayOddsSetupError("invalid")), (600, ["archived"], DONE)]

    assert world.start() == 1
    assert world.kinds() == "▶⚠"
    assert world.start() == 0


def test_a_killed_start_that_lost_nothing_is_not_a_stop(world: World) -> None:
    world.now = _at(9)
    world.runs = [(60, ["archived"], KeyboardInterrupt())]
    with pytest.raises(KeyboardInterrupt):
        world.start()

    world.now = _at(13)
    world.runs = [(200, ["archived"], DONE)]
    assert world.start() == 0

    assert world.kinds() == "▶🏁"
    assert world.stops() == []


def test_a_killed_start_is_a_stop_from_the_first_capture_it_lost(world: World) -> None:
    world.now = _at(9)
    world.runs = [(60, ["archived"], KeyboardInterrupt())]
    with pytest.raises(KeyboardInterrupt):
        world.start()

    world.finished_until = _at(9, 30)
    world.now = _at(13)
    world.runs = [(200, ["archived"], DONE)]
    assert world.start() == 0

    assert world.kinds() == "▶🏁"
    (stop,) = world.stops()
    assert stop["reason"] == "an earlier start ended before these captures"
    assert stop["stopped_at"] == _at(9, 43).isoformat()
    assert stop["resumed_at"] == _at(16, 20).isoformat()


def test_a_finished_day_is_not_started_again(world: World) -> None:
    world.runs = [(600, ["archived"], DONE)]
    assert world.start() == 0
    calls = list(world.calls)

    assert world.start() == 0

    assert world.calls == calls
    assert world.kinds() == "▶🏁"


@pytest.mark.parametrize("answer", [False, OSError("https://discord.com/api/webhooks/1/secret")])
def test_a_lost_notice_is_sent_again_at_the_next_start(
    world: World, answer: bool | Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    world.runs = [(600, ["archived"], DONE)]
    world.notice_answers = [True, answer, answer]
    assert world.start() == 0
    unsent = world.state()["unsent"]
    assert isinstance(unsent, dict)
    assert list(unsent) == ["finished"]

    world.notice_answers = [True]
    assert world.start() == 0

    assert world.state()["unsent"] == {}
    assert world.notices[-1].startswith("🏁")
    assert "secret" not in capsys.readouterr().err


def test_an_unanswered_notice_never_delays_a_capture(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("jra_van_retriever.workflows.race_day_automation._NOTICE_WAIT_SECONDS", 0.0)
    world.notice_answers = [None, None]
    world.runs = [(600, ["archived", "archived"], DONE)]
    capture = world.capture
    started: list[datetime] = []

    def timed(*args: object) -> RaceDayOddsRunResult:
        started.append(world.now)
        return capture(*args)  # type: ignore[arg-type]

    world.capture = timed  # type: ignore[method-assign, assignment]

    assert world.start() == 0

    # The first capture is planned at 09:15.
    assert started[0] <= _at(9, 13)

    # The start notice is still open, so it is not sent twice in the same start.
    assert world.kinds() == "▶🏁"
    unsent = world.state()["unsent"]
    assert isinstance(unsent, dict)
    assert set(unsent) == {"start", "finished"}


def test_a_lost_start_notice_is_repeated_long_before_the_first_capture(world: World) -> None:
    world.notice_answers = [False, OSError("no network yet"), True]
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.kinds() == "▶▶▶🏁"
    assert world.sleeps == [300]
    assert world.state()["unsent"] == {}


def test_a_delivered_start_notice_is_not_repeated_after_a_reboot(world: World) -> None:
    world.runs = [(0, [], KeyboardInterrupt())]
    saved: list[object] = []
    capture = world.capture

    def observe(*args: object) -> RaceDayOddsRunResult:
        saved.append(world.state()["sent"])
        return capture(*args)  # type: ignore[arg-type]

    world.capture = observe  # type: ignore[method-assign, assignment]
    with pytest.raises(KeyboardInterrupt):
        world.start()

    # The state on disk already knows the delivery before the long wait begins.
    assert isinstance(saved[0], dict)
    assert list(saved[0]) == ["start"]


@pytest.mark.parametrize(
    "content", ["not json", '{"format_version": 1, "outcome": "unknown"}', '{"format_version": 9}']
)
def test_an_unusable_state_file_does_not_stop_the_day(world: World, content: str) -> None:
    path = world.runtime / "race-day" / "20261226.json"
    path.write_text(content, encoding="utf-8")
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0

    assert world.state()["outcome"] == "completed"


def test_an_unwritable_state_does_not_stop_the_day(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: Path, values: object) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr("jra_van_retriever.workflows.race_day_automation.write_state", refuse)
    world.runs = [(600, ["archived"], DONE)]

    assert world.start() == 0
    assert world.kinds() == "▶🏁"
