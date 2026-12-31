"""Send the profit of recorded purchases once per race day, and again when it changes (ADR-066).

``race-day run`` calls this after the day's captures. Only totals leave the machine: no ticket,
race, ledger path or webhook address appears in a notice, a log line or an exception text.
"""

from __future__ import annotations

import sqlite3
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from cli.notification import DiscordNotifier
from configuration.data_paths import DataPaths
from data.loader.read_sqlite import SQLiteReader
from jra_van_retriever.acquisition.acquisition_lock import AcquisitionBlocked
from jra_van_retriever.acquisition.jvlink_runner import JVLinkToSQLiteError
from jra_van_retriever.config.profiles import ProfitReportProfile
from jra_van_retriever.progress.race_day_state import read_state, state_exists, write_state
from jra_van_retriever.retriever import DataRetriever
from jra_van_retriever.workflows.race_day_automation import WINDOW_END, WINDOW_START
from models.betting.policy import BettingPolicy
from models.betting.profit import (
    ProfitTotals,
    RaceResults,
    race_day_purchases,
    total_profit,
    year_purchases,
)
from models.betting.purchase_ledger import LedgerError, PurchaseLedger, parse_ledger
from models.serialization.ticket_payouts import PAYOUT_TABLE

_JST = ZoneInfo("Asia/Tokyo")
# Days whose notice is still sent late or corrected; provisional payouts are kept as long.
_REPORTED_DAYS = 14
# From this time on, a notice no longer waits for payouts or for the ledger's confirmation.
# The scheduled task still starts at 18:50 and 18:55.
_WAIT_UNTIL = time(18, 50)
# Sales close this long before the start (ADR-041).
_SALES_CLOSE = timedelta(minutes=2)
_SEND_SECONDS = 20.0
_RACE_TABLE = "NL_RA_RACE"
_BATCH_ROWS = 1000

type Figures = dict[str, int]


class ProfitSource(Protocol):
    """Reach the raw database and JV-Link for the profit notice."""

    def starts(self, day: date) -> Mapping[str, datetime]:
        """Return the start of each race of the day that was not cancelled, with changes."""

    def captures_remain(self, day: date, at: datetime) -> bool:
        """Return whether an odds capture of the day can still run."""

    def fetch(self, day: date) -> None:
        """Retrieve and keep the day's provisional payouts."""

    def results(self, year: int, today: date) -> RaceResults:
        """Return the known results of the year's races."""


class RetrieverProfitSource:
    """Connect the profit notice to the retriever and the raw database."""

    def __init__(self, retriever: DataRetriever, raw_db: Path) -> None:
        self._retriever = retriever
        self._reader = SQLiteReader(raw_db)

    def starts(self, day: date) -> Mapping[str, datetime]:
        """Return the start of each race of the day that was not cancelled, with changes."""
        return self._retriever.race_day_starts(day)

    def captures_remain(self, day: date, at: datetime) -> bool:
        """Return whether an odds capture of the day can still run."""
        return any(
            not self._retriever.race_day_capture_is_late(plan, at)
            for plan in self._retriever.race_day_pending(day)
        )

    def fetch(self, day: date) -> None:
        """Retrieve and keep the day's provisional payouts."""
        self._retriever.retrieve_race_day_payouts(day)

    def results(self, year: int, today: date) -> RaceResults:
        """Return the finalized results of the year and the recent provisional ones."""
        rows: list[Mapping[str, object]] = []
        cancelled: list[str] = []
        for age in range(_REPORTED_DAYS):
            day = today - timedelta(days=age)
            if day.year == year:
                provisional = self._retriever.race_day_payouts(day)
                rows.extend(provisional.rows)
                cancelled.extend(provisional.cancelled)
        with self._reader.snapshot() as connection:
            rows.extend(self._rows(connection, PAYOUT_TABLE, "idYear = ?", (str(year),)))
            # A cancelled race has no payout row, only this mark on its race card.
            rows.extend(
                self._rows(
                    connection, _RACE_TABLE, "idYear = ? AND headDataKubun = ?", (str(year), "9")
                )
            )
        return RaceResults.from_rows(rows, cancelled)

    def _rows(
        self, connection: sqlite3.Connection, table: str, where: str, parameters: tuple[str, ...]
    ) -> list[Mapping[str, object]]:
        names = [name for name, _ in self._reader.columns(connection, table)]
        return [
            dict(zip(names, row, strict=True))
            for batch in self._reader.iter_rows(
                connection, table, names, batch_size=_BATCH_ROWS, where=where, parameters=parameters
            )
            for row in batch
        ]


@dataclass
class _State:
    """Hold the first reported day and the figures of the last accepted notice by day."""

    since: date
    # None marks a day whose ledger could not be read.
    sent: dict[str, Figures | None] = field(default_factory=dict)

    @classmethod
    def from_json(cls, value: Mapping[str, object] | None) -> _State | None:
        """Return the stored state, or None when it is missing or invalid."""
        if value is None:
            return None
        since, sent = value.get("since"), value.get("sent")
        try:
            first = date.fromisoformat(str(since))
        except ValueError:
            return None
        names = _figures(ProfitTotals()).keys()
        if not isinstance(sent, dict) or not all(
            figures is None
            or (
                isinstance(figures, dict)
                and figures.keys() == names
                and all(type(figure) is int for figure in figures.values())
            )
            for figures in sent.values()
        ):
            return None
        return cls(first, dict(sent))

    def to_json(self) -> dict[str, object]:
        """Return the persisted form."""
        return {"since": self.since.isoformat(), "sent": self.sent}


class ProfitReporter:
    """Decide which race days need a notice now, and send them."""

    def __init__(
        self,
        source: ProfitSource,
        ledger_path: Path,
        state_path: Path,
        send: Callable[[str], bool],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._source = source
        self._ledger_path = ledger_path
        self._state_path = state_path
        self._send = send
        self._clock = clock or _clock
        self._results: dict[int, RaceResults] = {}

    def run(self) -> None:
        """Send every due notice.

        Nothing happens while the day's races or captures remain, or outside the daily window.
        """
        now = self._clock().astimezone(_JST)
        today = now.date()
        if not WINDOW_START <= now.time() < WINDOW_END:
            return
        # First of all, so that a day without any attempt to send is still made up for later.
        state = self._load(today)
        if state is None:
            return
        starts = self._source.starts(today)
        if starts and (now < max(starts.values()) or self._source.captures_remain(today, now)):
            return
        if starts:
            self._fetch(today, starts)
        ledger = _read_ledger(self._ledger_path)
        first = today - timedelta(days=_REPORTED_DAYS - 1)
        state.sent = {day: sent for day, sent in state.sent.items() if day >= f"{first:%Y%m%d}"}
        day = max(first, state.since)
        while day <= today:
            self._report(day, now, ledger, state)
            day += timedelta(days=1)

    def text(self, day: date) -> str:
        """Return the day's notice as it stands now, without retrieving or sending anything.

        Raises:
            ValueError: If the day is after today; its year's totals would not be of that year.
        """
        today = self._clock().astimezone(_JST).date()
        if day > today:
            raise ValueError("the date must not be after today")
        ledger = _read_ledger(self._ledger_path)
        if ledger is None:
            return _ledger_failure(day)
        last_start = max(self._source.starts(day).values(), default=None)
        return self._compose(day, today, ledger, _confirmed(ledger, day, last_start), None)

    def _fetch(self, today: date, races: Mapping[str, datetime]) -> None:
        """Keep the provisional payouts before a long retrieval can block them."""
        results = self._year_results(today.year, today)
        if all(results.has(race_id) for race_id in races):
            return
        try:
            self._source.fetch(today)
        except (
            AcquisitionBlocked,
            JVLinkToSQLiteError,
            OSError,
            ValueError,
            ET.ParseError,
            sqlite3.Error,
        ) as exc:
            _log(f"payouts not retrieved, retrying at the next start ({type(exc).__name__})")
        self._results.clear()

    def _report(
        self, day: date, now: datetime, ledger: PurchaseLedger | None, state: _State
    ) -> None:
        last_start = max(self._source.starts(day).values(), default=None)
        purchases = race_day_purchases(ledger.purchases, day) if ledger is not None else ()
        key = f"{day:%Y%m%d}"
        # A day that was already sent is compared even when a correction left it empty.
        if last_start is None and not purchases and key not in state.sent:
            return
        previous = state.sent.get(key)
        waited = now >= datetime.combine(day, _WAIT_UNTIL, _JST)
        figures: Figures | None = None
        if ledger is None:
            if key in state.sent or not waited:
                return
            text = _ledger_failure(day)
        else:
            totals = total_profit(purchases, self._year_results(day.year, now.date()))
            figures = _figures(totals)
            confirmed = _confirmed(ledger, day, last_start)
            if key in state.sent:
                if figures == previous:
                    return
            elif not waited and (totals.undecided_races or not confirmed):
                return
            text = self._compose(
                day, now.date(), ledger, confirmed, (previous,) if key in state.sent else None
            )
        # Without a writable state the same notice would be sent at every start.
        if not self._save(state):
            return
        if not self._send(text):
            _log(f"{key} not accepted, retrying at the next start")
            return
        _log(f"{key} {'update ' if key in state.sent else ''}sent")
        state.sent[key] = figures
        self._save(state)

    def _compose(
        self,
        day: date,
        today: date,
        ledger: PurchaseLedger,
        confirmed: bool,
        update_of: tuple[Figures | None] | None,
    ) -> str:
        results = self._year_results(day.year, today)
        through = min(today, date(day.year, 12, 31))
        of_day = total_profit(race_day_purchases(ledger.purchases, day), results)
        of_year = total_profit(year_purchases(ledger.purchases, through), results)
        remaining = BettingPolicy().annual_budget_yen - ledger.annual_spent_yen(day.year)
        lines = [_heading(day) + (" (更新)" if update_of else ""), *_total_lines(of_day)]
        if update_of and (previous := update_of[0]) is not None and previous["races"]:
            before = previous["receipt_yen"] - previous["purchased_yen"]
            lines.append(f"前の通知の収支 {_signed(before)}")
        if not confirmed:
            lines.append("⚠️ 台帳の記録が未確認です。手で買った馬券があれば記録してください")
        lines += [
            "",
            f"### {day.year}年の合計 ({_month_day(through)}まで)",
            *_total_lines(of_year),
            f"年間の購入枠の残り {max(remaining, 0):,}円"
            + (f" ({-remaining:,}円の超過)" if remaining < 0 else ""),
        ]
        note = "-# 手数料は含みません"
        if of_day.provisional or of_year.provisional:
            note += "。速報の払戻を含みます。確定と違えば更新を送ります"
        return "\n".join([*lines, note])

    def _year_results(self, year: int, today: date) -> RaceResults:
        if year not in self._results:
            self._results[year] = self._source.results(year, today)
        return self._results[year]

    def _load(self, today: date) -> _State | None:
        """Return the state, or None when it cannot be used now.

        A new state starts today. A file that exists but cannot be read is not replaced:
        without it, a notice that was already sent would be sent again.
        """
        try:
            exists = state_exists(self._state_path)
        except OSError as exc:
            _log(f"state not read ({type(exc).__name__})")
            return None
        state = _State.from_json(read_state(self._state_path))
        if state is None:
            if exists:
                _log("state unusable, starting again from today")
            state = _State(today)
            if not self._save(state):
                return None
        return state

    def _save(self, state: _State) -> bool:
        try:
            write_state(self._state_path, state.to_json())
        except OSError as exc:
            _log(f"state not saved ({type(exc).__name__})")
            return False
        return True


def send_due_profit_reports(
    data_config: Path, jvlink_config: Path, settings: ProfitReportProfile
) -> None:
    """Send the profit notices that are due, holding the race-day run lock.

    Raises:
        RaceDayRunActive: If another race-day run is active.
    """
    paths = DataPaths.from_toml(data_config)
    retriever = DataRetriever.from_toml(data_config=data_config, jvlink_config=jvlink_config)
    notifier = DiscordNotifier(settings.webhook_url_file)

    def send(text: str) -> bool:
        try:
            return notifier.send(text).result(timeout=_SEND_SECONDS)
        except TimeoutError:
            return False

    with retriever.race_day_run_lock():
        ProfitReporter(
            RetrieverProfitSource(retriever, paths.raw_db),
            settings.purchase_ledger,
            paths.jvlink_runtime_dir / "race-day" / "profit.json",
            send,
        ).run()


def profit_report_text(
    data_config: Path, jvlink_config: Path, settings: ProfitReportProfile, day: date
) -> str:
    """Return one race day's notice without retrieving, sending or storing anything."""
    paths = DataPaths.from_toml(data_config)
    retriever = DataRetriever.from_toml(
        data_config=data_config,
        jvlink_config=jvlink_config,
        create_runtime=False,
        validate_executable=False,
    )
    return ProfitReporter(
        RetrieverProfitSource(retriever, paths.raw_db),
        settings.purchase_ledger,
        paths.jvlink_runtime_dir / "race-day" / "profit.json",
        lambda _text: False,
    ).text(day)


def _read_ledger(path: Path) -> PurchaseLedger | None:
    try:
        return parse_ledger(path.read_bytes())
    except (OSError, LedgerError) as exc:
        # The text may hold the path or a purchase, so only the type is shown.
        _log(f"the ledger cannot be read ({type(exc).__name__})")
        return None


def _confirmed(ledger: PurchaseLedger, day: date, last_start: datetime | None) -> bool:
    """Return whether the ledger was confirmed after the day's last sales close."""
    required = (
        last_start - _SALES_CLOSE
        if last_start is not None
        else datetime.combine(day, time(0), _JST)
    )
    latest = ledger.latest_confirmation
    return latest is not None and latest >= required


def _figures(totals: ProfitTotals) -> Figures:
    """Return the values whose change is worth another notice."""
    return {
        "purchased_yen": totals.purchased_yen,
        "receipt_yen": totals.receipt_yen,
        "races": totals.races,
        "hit_races": totals.hit_races,
        "undecided_races": totals.undecided_races,
        "undecided_yen": totals.undecided_yen,
        "unsettleable_races": totals.unsettleable_races,
        "unsettleable_yen": totals.unsettleable_yen,
    }


def _total_lines(totals: ProfitTotals) -> list[str]:
    lines: list[str] = []
    if totals.races:
        refund = f" (うち返還 {totals.refund_yen:,}円)" if totals.refund_yen else ""
        rate = totals.recovery_permille
        assert rate is not None  # a decided race has a purchase
        lines += [
            f"購入 {totals.purchased_yen:,}円 → 受取 {totals.receipt_yen:,}円{refund}",
            f"**収支 {_signed(totals.profit_yen)}** (回収率{rate // 10}.{rate % 10}%)",
            f"買ったレース {totals.races}、当たったレース {totals.hit_races}",
        ]
    if totals.undecided_races:
        lines.append(
            f"⚠️ 未確定 {totals.undecided_races}レース・購入{totals.undecided_yen:,}円"
            " (収支に入れていません)"
        )
    if totals.unsettleable_races:
        lines.append(
            f"⚠️ 精算できない {totals.unsettleable_races}レース・購入{totals.unsettleable_yen:,}円"
            " (収支に入れていません)。手で確認してください"
        )
    return lines or ["購入なし"]


def _ledger_failure(day: date) -> str:
    return f"{_heading(day)}\n⚠️ 台帳を読めないため、収支を出せません。台帳を直すと、更新を送ります"


def _heading(day: date) -> str:
    return f"## 📊 {_month_day(day)}の収支"


def _month_day(day: date) -> str:
    return f"{day.month}月{day.day}日"


def _signed(yen: int) -> str:
    return f"{yen:+,}円" if yen else "±0円"


def _clock() -> datetime:
    return datetime.now(UTC)


def _log(message: str) -> None:
    print(f"profit report: {message}", file=sys.stderr)
