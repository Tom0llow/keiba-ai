"""Tests for when the profit notice is sent and what it says (ADR-066)."""

import json
import sqlite3
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from cli.profit_report import ProfitReporter
from jra_van_retriever.acquisition.acquisition_lock import AcquisitionBlocked
from jra_van_retriever.acquisition.jvlink_runner import JVLinkToSQLiteError
from models.betting.profit import RaceResults
from models.betting.purchase_ledger import append_entries, new_ledger, parse_bet
from tests.payout_fixtures import payout_row

JST = ZoneInfo("Asia/Tokyo")
SATURDAY, SUNDAY = date(2027, 1, 9), date(2027, 1, 10)
FIRST, LAST = "2027011006010401", "2027011006010412"
SATURDAY_RACE = "2027010906010312"
FIGURES = (
    "purchased_yen",
    "receipt_yen",
    "races",
    "hit_races",
    "undecided_races",
    "undecided_yen",
    "unsettleable_races",
    "unsettleable_yen",
)


class World:
    """Hold the clock, JV-Link, the ledger file and the notices of one test."""

    def __init__(self, root: Path) -> None:
        self.now = at(16, 30)
        self.starts_by_day: dict[date, dict[str, datetime]] = {
            SUNDAY: {FIRST: at(9, 55), LAST: at(16, 25)}
        }
        self.captures_left = False
        # Payout rows that the next retrieval finds, and those already known.
        self.available: list[dict[str, object]] = []
        self.known: list[dict[str, object]] = []
        self.fetched: list[date] = []
        self.fetch_error: Exception | None = None
        self.ledger = root / "private" / "ledger.jsonl"
        self.ledger.parent.mkdir()
        self.state = root / "race-day" / "profit.json"
        self.notices: list[str] = []
        self.accepted = True

    def starts(self, day: date) -> Mapping[str, datetime]:
        return self.starts_by_day.get(day, {})

    def captures_remain(self, day: date, at: datetime) -> bool:
        return self.captures_left

    def fetch(self, day: date) -> None:
        self.fetched.append(day)
        if self.fetch_error is not None:
            raise self.fetch_error
        self.known += self.available

    def results(self, year: int, today: date) -> RaceResults:
        return RaceResults.from_rows(row for row in self.known if row["idYear"] == str(year))

    def record(self, *bets: str, when: datetime | None = None) -> None:
        moment = (when or self.now).astimezone(UTC)
        data = self.ledger.read_bytes() if self.ledger.exists() else new_ledger()
        self.ledger.write_bytes(
            append_entries(
                data, [parse_bet(bet, recorded_at=moment) for bet in bets], confirmed_at=moment
            )
        )

    def run(self, now: datetime | None = None) -> list[str]:
        """Run one start and return the notices that it sent."""
        self.now = now or self.now
        before = len(self.notices)
        self.reporter().run()
        return self.notices[before:]

    def reporter(self) -> ProfitReporter:
        return ProfitReporter(
            self, self.ledger, self.state, self._send, clock=lambda: self.now.astimezone(UTC)
        )

    def _send(self, text: str) -> bool:
        self.notices.append(text)
        return self.accepted


def at(hour: int, minute: int, day: date = SUNDAY) -> datetime:
    return datetime.combine(day, time(hour, minute), JST)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_the_notice_shows_the_day_and_the_year(world: World) -> None:
    world.starts_by_day[SATURDAY] = {SATURDAY_RACE: at(16, 25, SATURDAY)}
    world.known = [payout_row(SATURDAY_RACE)]
    world.available = [payout_row(FIRST, kubun="1"), payout_row(LAST, kubun="1")]
    world.record(f"{SATURDAY_RACE}:win:01:2000", when=at(16, 24, SATURDAY))
    world.record(f"{FIRST}:quinella:03-07:100", f"{LAST}:win:03:900", when=at(16, 24))

    (notice,) = world.run(at(16, 40))

    assert notice == (
        "## 📊 1月10日の収支\n"
        "購入 1,000円 → 受取 1,200円\n"
        "**収支 +200円** (回収率120.0%)\n"
        "買ったレース 2、当たったレース 1\n"
        "\n"
        "### 2027年の合計 (1月10日まで)\n"
        "購入 3,000円 → 受取 1,200円\n"
        "**収支 -1,800円** (回収率40.0%)\n"
        "買ったレース 3、当たったレース 1\n"
        "年間の購入枠の残り 97,000円\n"
        "-# 手数料は含みません。速報の払戻を含みます。確定と違えば更新を送ります"
    )


@pytest.mark.parametrize("reason", ["before the last start", "captures remain"])
def test_nothing_happens_while_the_race_day_goes_on(world: World, reason: str) -> None:
    world.record()
    world.captures_left = reason == "captures remain"

    sent = world.run(at(16, 24) if reason == "before the last start" else at(18, 55))

    assert (sent, world.fetched) == ([], [])


@pytest.mark.parametrize(("hour", "minute"), [(5, 59), (19, 0), (23, 30)])
def test_nothing_happens_outside_the_daily_window(world: World, hour: int, minute: int) -> None:
    world.record()

    assert world.run(at(hour, minute, SUNDAY + timedelta(days=1))) == []
    assert not world.state.exists()


def test_a_first_evening_without_any_attempt_is_made_up_for(world: World) -> None:
    # Two starts wait for the confirmation; then the PC is off until the next morning.
    world.known = [payout_row(FIRST), payout_row(LAST)]
    world.record(f"{LAST}:win:07:100", when=at(12, 0))
    assert world.run(at(16, 30)) == []
    assert world.run(at(18, 45)) == []

    (notice,) = world.run(at(6, 1, SUNDAY + timedelta(days=1)))

    assert notice.startswith("## 📊 1月10日の収支\n購入 100円")


def test_a_first_evening_with_a_locked_database_is_made_up_for(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.record(when=at(16, 24))
    with monkeypatch.context() as locked:
        locked.setattr(
            World, "starts", Mock(side_effect=sqlite3.OperationalError("database is locked"))
        )
        with pytest.raises(sqlite3.OperationalError):
            world.run(at(18, 55))

    assert len(world.run(at(6, 1, SUNDAY + timedelta(days=1)))) == 1


def test_a_record_after_the_evening_waits_for_the_last_race_of_the_next_race_day(
    world: World,
) -> None:
    world.starts_by_day[SATURDAY] = {SATURDAY_RACE: at(16, 25, SATURDAY)}
    world.known = [payout_row(SATURDAY_RACE)]
    world.record(when=at(16, 24, SATURDAY))
    assert len(world.run(at(16, 40, SATURDAY))) == 1
    world.record(f"{SATURDAY_RACE}:win:07:100", when=at(20, 0, SATURDAY))
    world.available = [payout_row(FIRST), payout_row(LAST)]

    assert world.run(at(6, 1)) == []
    assert world.run(at(16, 20)) == []
    world.record(when=at(16, 24))
    update, notice = world.run(at(16, 40))

    assert update.startswith("## 📊 1月9日の収支 (更新)\n購入 100円 → 受取 480円")
    assert notice.startswith("## 📊 1月10日の収支\n購入なし")


def test_the_notice_waits_for_payouts_and_the_confirmation_and_is_sent_once(world: World) -> None:
    world.record(f"{LAST}:win:07:100", when=at(16, 20))

    # The payout of the last race is missing, and the ledger was confirmed before sales closed.
    world.available = [payout_row(FIRST, kubun="1")]
    assert world.run(at(16, 30)) == []
    world.available = [payout_row(FIRST, kubun="1"), payout_row(LAST, kubun="1")]
    assert world.run(at(16, 35)) == []
    world.record(when=at(16, 38))
    (notice,) = world.run(at(16, 40))
    assert "**収支 +380円**" in notice
    assert "未確認" not in notice

    # A new process reads the state; the payouts are complete, so JV-Link is left alone.
    assert world.run(at(16, 45)) == []
    assert world.run(at(18, 55)) == []
    assert world.fetched == [SUNDAY, SUNDAY]


def test_a_confirmed_ledger_still_waits_for_the_payout_of_a_purchase(world: World) -> None:
    world.record(f"{LAST}:win:07:100", when=at(16, 24))
    world.available = [payout_row(FIRST, kubun="1")]
    assert world.run(at(16, 30)) == []

    world.available = [payout_row(LAST, kubun="1")]
    (notice,) = world.run(at(16, 35))

    assert "未確定" not in notice


@pytest.mark.parametrize(
    "error",
    [
        JVLinkToSQLiteError("JV-Link returned {'0B12': -303}"),
        AcquisitionBlocked("another process"),
        OSError("disk"),
        sqlite3.OperationalError("locked"),
    ],
)
def test_the_notice_goes_out_at_18_50_although_the_payouts_cannot_be_retrieved(
    world: World, error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    world.record(f"{LAST}:win:07:100", when=at(16, 24))
    world.fetch_error = error

    assert world.run(at(18, 45)) == []
    (notice,) = world.run(at(18, 50))

    assert "未確定 1レース・購入100円" in notice
    assert f"payouts not retrieved, retrying at the next start ({type(error).__name__})" in (
        capsys.readouterr().err
    )


def test_a_race_day_without_purchases_is_announced(world: World) -> None:
    world.record(when=at(16, 24))
    world.available = [payout_row(FIRST), payout_row(LAST)]

    (notice,) = world.run(at(16, 40))

    assert notice == (
        "## 📊 1月10日の収支\n購入なし\n\n### 2027年の合計 (1月10日まで)\n購入なし\n"
        "年間の購入枠の残り 100,000円\n-# 手数料は含みません"
    )


def test_from_18_50_the_notice_says_what_is_missing(world: World) -> None:
    world.record(f"{FIRST}:win:07:100", f"{FIRST}:win:01:100", f"{LAST}:win:07:300", when=at(12, 0))
    world.known = [payout_row(FIRST, flags=("FuseirituFlag0",))]
    world.fetch_error = AcquisitionBlocked("another process")

    assert world.run(at(18, 45)) == []
    (notice,) = world.run(at(18, 50))

    assert notice.startswith(
        "## 📊 1月10日の収支\n"
        "⚠️ 未確定 1レース・購入300円 (収支に入れていません)\n"
        "⚠️ 精算できない 1レース・購入200円 (収支に入れていません)。手で確認してください\n"
        "⚠️ 台帳の記録が未確認です。手で買った馬券があれば記録してください\n"
    )
    assert "購入枠の残り 99,500円" in notice
    assert "**収支" not in notice


def test_a_later_record_or_payout_sends_one_update(world: World) -> None:
    world.available = [payout_row(FIRST, kubun="1"), payout_row(LAST, kubun="1")]
    world.record(f"{FIRST}:win:07:100", when=at(12, 0))
    (first,) = world.run(at(18, 50))
    assert "未確認" in first

    world.record(f"{LAST}:win:01:1000", when=at(21, 0))
    monday = SUNDAY + timedelta(days=1)
    (update,) = world.run(at(6, 1, monday))
    assert update.startswith("## 📊 1月10日の収支 (更新)\n購入 1,100円 → 受取 480円\n")
    assert "前の通知の収支 +380円\n" in update
    assert "(1月11日まで)" in update
    assert "未確認" not in update

    # Finalized payouts with the same values are no news; a different value is.
    world.known = [payout_row(FIRST), payout_row(LAST)]
    assert world.run(at(6, 5, monday)) == []
    world.known = [payout_row(FIRST), payout_row(LAST, paid={"win": {"01": 990}})]
    (corrected,) = world.run(at(6, 10, monday))
    assert "受取 10,380円" in corrected
    assert "速報" not in corrected
    assert world.run(at(6, 15, monday)) == []


@pytest.mark.parametrize("figure", FIGURES)
def test_a_change_of_any_reported_figure_sends_an_update(world: World, figure: str) -> None:
    world.record(when=at(16, 24))
    world.known = [payout_row(FIRST), payout_row(LAST)]
    assert len(world.run(at(16, 40))) == 1
    state = json.loads(world.state.read_text(encoding="utf-8"))
    assert state["sent"] == {"20270110": dict.fromkeys(FIGURES, 0)}

    state["sent"]["20270110"][figure] = 1
    world.state.write_text(json.dumps(state), encoding="utf-8")

    assert len(world.run(at(16, 45))) == 1
    assert world.run(at(16, 50)) == []


@pytest.mark.parametrize("flags", [(), ("TokubaraiFlag0",)])
def test_a_purchase_added_to_a_race_outside_the_totals_sends_an_update(
    world: World, flags: tuple[str, ...]
) -> None:
    # The first race is undecided without a row and cannot be settled with the flag.
    world.known = [payout_row(LAST), *([payout_row(FIRST, flags=flags)] if flags else [])]
    world.record(f"{FIRST}:win:07:100", when=at(16, 24))
    (notice,) = world.run(at(18, 50))
    assert "1レース・購入100円" in notice

    world.record(f"{FIRST}:win:07:5000", when=at(18, 52))
    (update,) = world.run(at(18, 55))

    assert "1レース・購入5,100円" in update
    assert "購入枠の残り 94,900円" in update


def test_a_confirmation_alone_sends_no_update(world: World) -> None:
    world.record(when=at(12, 0))
    assert len(world.run(at(18, 50))) == 1
    world.record(when=at(18, 52))

    assert world.run(at(18, 55)) == []


def test_a_day_missed_in_the_evening_is_sent_the_next_morning(world: World) -> None:
    world.record(when=at(16, 24))
    world.accepted = False
    assert len(world.run(at(18, 55))) == 1

    world.accepted = True
    (notice,) = world.run(at(6, 1, SUNDAY + timedelta(days=1)))

    assert notice.startswith("## 📊 1月10日の収支\n")


def test_a_refused_notice_is_sent_again_at_the_next_start(world: World) -> None:
    world.record(when=at(16, 24))
    world.accepted = False
    refused = world.run(at(16, 40))
    world.accepted = True

    assert world.run(at(16, 45)) == refused
    assert world.run(at(16, 50)) == []


def test_nothing_is_sent_while_the_state_cannot_be_written(world: World) -> None:
    world.record(when=at(16, 24))
    world.state.parent.write_text("not a directory", encoding="utf-8")

    assert world.run(at(16, 40)) == []

    world.state.parent.unlink()
    assert len(world.run(at(16, 45))) == 1


def test_nothing_is_sent_when_an_existing_state_cannot_be_updated(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.record(when=at(12, 0))
    assert world.run(at(16, 40)) == []
    assert world.state.exists()

    with monkeypatch.context() as full:
        full.setattr("cli.profit_report.write_state", Mock(side_effect=OSError("disk full")))
        assert world.run(at(18, 50)) == []

    assert len(world.run(at(18, 55))) == 1


def test_a_purchase_moved_to_another_day_updates_both_days(world: World) -> None:
    # The ticket of Sunday was recorded for Tuesday, which has no race.
    tuesday = SUNDAY + timedelta(days=2)
    wrong = f"{tuesday:%Y%m%d}06010401"
    world.known = [payout_row(FIRST), payout_row(LAST)]
    world.record(f"{wrong}:win:07:1000", when=at(16, 24))
    assert len(world.run(at(16, 40))) == 1
    (undecided,) = world.run(at(18, 50, tuesday))
    assert "1月12日の収支\n⚠️ 未確定 1レース・購入1,000円" in undecided

    world.ledger.write_bytes(world.ledger.read_bytes().replace(wrong.encode(), FIRST.encode()))
    corrected, emptied = world.run(at(18, 55, tuesday))

    assert corrected.startswith("## 📊 1月10日の収支 (更新)\n購入 1,000円 → 受取 4,800円")
    assert emptied.startswith("## 📊 1月12日の収支 (更新)\n購入なし")
    assert world.run(at(6, 0, tuesday + timedelta(days=1))) == []


def test_days_before_the_first_run_and_older_than_two_weeks_are_left_alone(world: World) -> None:
    world.starts_by_day[SATURDAY] = {SATURDAY_RACE: at(16, 25, SATURDAY)}
    world.record(f"{SATURDAY_RACE}:win:07:100", when=at(16, 24))
    world.known = [payout_row(SATURDAY_RACE)]
    (notice,) = world.run(at(18, 50))
    assert "1月10日" in notice

    # Only the days from the first run on are corrected, for 14 days.
    world.record(f"{SATURDAY_RACE}:win:01:100", f"{FIRST}:win:01:100", when=at(20, 0))
    world.known.append(payout_row(FIRST))
    assert world.run(at(6, 0, SUNDAY + timedelta(days=14))) == []
    (update,) = world.run(at(6, 0, SUNDAY + timedelta(days=13)))
    assert update.startswith("## 📊 1月10日の収支 (更新)")


def test_the_year_changes_with_the_race_date(world: World) -> None:
    december, january = date(2026, 12, 27), date(2027, 1, 4)
    old, new = "2026122706050812", "2027010406010112"
    world.starts_by_day = {
        december: {old: at(16, 25, december)},
        january: {new: at(16, 25, january)},
    }
    world.known = [payout_row(old), payout_row(new)]
    world.record(f"{old}:win:07:700", when=at(16, 24, december))
    (first,) = world.run(at(16, 40, december))
    assert "### 2026年の合計 (12月27日まで)" in first

    world.record(f"{old}:win:01:200", f"{new}:win:01:300", when=at(16, 24, january))
    update, notice = world.run(at(16, 40, january))

    # The correction of December totals 2026, and January starts from zero.
    assert "## 📊 12月27日の収支 (更新)" in update
    assert "### 2026年の合計 (12月31日まで)\n購入 900円 → 受取 3,360円" in update
    assert "購入枠の残り 99,100円" in update
    assert "### 2027年の合計 (1月4日まで)\n購入 300円 → 受取 0円\n**収支 -300円**" in notice
    assert "購入枠の残り 99,700円" in notice


@pytest.mark.parametrize("broken", [None, b"private text\n"])
def test_an_unreadable_ledger_is_announced_once_and_then_updated(
    world: World, broken: bytes | None, capsys: pytest.CaptureFixture[str]
) -> None:
    if broken is not None:
        world.ledger.write_bytes(broken)
    assert world.run(at(16, 40)) == []
    (notice,) = world.run(at(18, 50))
    assert notice.startswith("## 📊 1月10日の収支\n⚠️ 台帳を読めないため")
    assert world.run(at(18, 55)) == []

    world.ledger.unlink(missing_ok=True)
    world.known = [payout_row(FIRST)]
    world.record(f"{FIRST}:win:07:100", when=at(20, 0))
    (update,) = world.run(at(6, 0, SUNDAY + timedelta(days=1)))
    assert update.startswith("## 📊 1月10日の収支 (更新)\n購入 100円")
    assert "前の通知" not in update
    log = capsys.readouterr().err
    assert "private" not in log + "".join(world.notices)
    assert "480" not in log


def test_a_cancelled_race_day_with_purchases_is_reported(world: World) -> None:
    world.starts_by_day = {}
    world.known = [payout_row(FIRST, kubun="9")]
    world.record(f"{FIRST}:win:07:500", when=at(9, 0))

    (notice,) = world.run(at(12, 0))

    assert "購入 500円 → 受取 500円 (うち返還 500円)\n**収支 ±0円** (回収率100.0%)" in notice
    assert "当たったレース 0" in notice


def test_spending_over_the_annual_budget_is_shown(world: World) -> None:
    world.known = [payout_row(FIRST), payout_row(LAST)]
    world.record(f"{LAST}:win:01:103000", when=at(16, 24))

    (notice,) = world.run(at(16, 40))

    assert "年間の購入枠の残り 0円 (3,000円の超過)" in notice


@pytest.mark.parametrize(
    "content",
    [
        "{",
        json.dumps({"format_version": 1, "since": "x", "sent": {}}),
        json.dumps({"format_version": 1, "since": "2027-01-10", "sent": {"20270110": {"a": 1}}}),
        json.dumps({"format_version": 1, "since": "2027-01-10", "sent": []}),
    ],
)
def test_an_unusable_state_starts_again_from_today(
    world: World, content: str, capsys: pytest.CaptureFixture[str]
) -> None:
    world.state.parent.mkdir()
    world.state.write_text(content, encoding="utf-8")
    world.record(when=at(16, 24))

    assert len(world.run(at(16, 40))) == 1
    assert "state unusable, starting again from today" in capsys.readouterr().err
    assert world.run(at(16, 45)) == []


def test_a_state_that_cannot_be_read_now_neither_repeats_nor_forgets(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world.record(when=at(16, 24))
    assert len(world.run(at(16, 40))) == 1
    before = world.state.read_bytes()

    def refuse(path: Path) -> bytes:
        if path == world.state:
            raise PermissionError(13, "in use", str(path))
        return original(path)

    original = Path.read_bytes
    with monkeypatch.context() as held:
        held.setattr(Path, "read_bytes", refuse)
        assert world.run(at(16, 45)) == []

    assert "state not read (PermissionError)" in capsys.readouterr().err
    assert world.state.read_bytes() == before
    assert world.run(at(16, 50)) == []


def test_the_text_of_a_later_day_is_refused(world: World) -> None:
    world.record(f"{FIRST}:win:07:100", when=at(16, 24))

    for day in (SUNDAY + timedelta(days=1), date(2028, 1, 10)):
        with pytest.raises(ValueError, match="must not be after today"):
            world.reporter().text(day)


def test_the_text_of_a_day_is_shown_without_any_effect(world: World) -> None:
    world.known = [payout_row(FIRST)]
    world.record(f"{FIRST}:win:07:100", when=at(16, 24))

    text = world.reporter().text(SUNDAY)

    assert text.startswith("## 📊 1月10日の収支\n購入 100円 → 受取 480円\n")
    assert (world.notices, world.fetched, world.state.exists()) == ([], [], False)
