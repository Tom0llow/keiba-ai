"""Buy one order: check, enter, compare, record the intent, send once, record the outcome."""

from __future__ import annotations

import time as monotonic_time
from collections.abc import Callable
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from typing import Final, Literal

from models.betting.purchase_ledger import PurchaseLedger
from purchasing.guard import Limits, PurchaseRefused, check_order, check_switches
from purchasing.journal import JournalError, Outcome, PurchaseJournal
from purchasing.order import PurchaseOrder
from purchasing.site import (
    ButtonNotPressed,
    ListedBet,
    PurchaseList,
    QuestionChanged,
    Receipt,
    SiteError,
    SiteMismatch,
    SiteUnavailable,
    VotingSite,
)

Mode = Literal["dry-run", "auto"]
_ATTEMPTS: Final = 2
# A page that is busy must not press a button long after the last check, for example after a stop.
_LONGEST_PRESS_SECONDS: Final = 2.0


@dataclass(frozen=True)
class PurchaseReport:
    """The end of one run.

    Attributes:
        outcome: ``checked`` for a dry run, otherwise the recorded outcome.
        reason: Short code that says why a sent race was not or perhaps not bought, or that the
            deposit does not cover the order of a dry run.
        recorded: Whether the purchases are in the ledger.
        seconds: Duration of each finished step, for planning the time before the sales close.
    """

    outcome: Outcome | Literal["checked"]
    recorded: bool
    reason: str | None = None
    seconds: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class PurchaseWorkflow:
    """Connect the checks, the journal, the ledger and the site.

    Attributes:
        journal: State shared by all purchases of this PC.
        read_ledger: Reads the current ledger.
        record: Adds the bought order to the ledger without a confirmation.
        open_site: Signs in and yields a session; leaving it signs out.
        limits: The highest allowed sums.
        send_lead: Time before the sales close after which nothing is sent.
        clock: Returns the current time.
    """

    journal: PurchaseJournal
    read_ledger: Callable[[], PurchaseLedger]
    record: Callable[[PurchaseOrder, datetime], None]
    open_site: Callable[[], AbstractContextManager[VotingSite]]
    limits: Limits
    send_lead: timedelta
    clock: Callable[[], datetime]

    def run(self, order: PurchaseOrder, mode: Mode) -> PurchaseReport:
        """Buy the order, or in a dry run stop just before sending.

        Raises:
            PurchaseRefused: If a condition does not hold; nothing was sent.
            SiteError: If the site could not be used; nothing was sent.
            JournalError, LedgerError, OSError: If a record cannot be used; nothing was sent.
        """
        self._check(order, mode)
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                return self._attempt(order, mode)
            except SiteUnavailable:
                # Only failures before the record of the race get here; see _send.
                if attempt == _ATTEMPTS:
                    raise
                self._check(order, mode)
        raise AssertionError("unreachable")

    def _check(self, order: PurchaseOrder, mode: Mode, *, sending: bool = False) -> None:
        sent = check_switches(
            self.journal, buying=mode == "auto", ignore=order.race_id if sending else None
        )
        check_order(
            order,
            now=self.clock(),
            sent=sent,
            ledger=self.read_ledger(),
            limits=self.limits,
            send_lead=self.send_lead,
        )

    def _attempt(self, order: PurchaseOrder, mode: Mode) -> PurchaseReport:
        report: PurchaseReport | None = None
        started = monotonic_time.monotonic()
        try:
            with self.open_site() as site:
                report = self._use(site, order, mode, started)
        except SiteError:
            # A failed sign-out must not hide what was already bought and recorded.
            if report is None:
                raise
        assert report is not None
        return report

    def _use(
        self, site: VotingSite, order: PurchaseOrder, mode: Mode, started: float
    ) -> PurchaseReport:
        seconds: dict[str, float] = {}

        def lap(step: str) -> None:
            nonlocal started
            now = monotonic_time.monotonic()
            seconds[step] = round(now - started, 1)
            started = now

        lap("sign_in")
        if site.read_list() != PurchaseList((), 0):
            raise SiteMismatch("the purchase list was not empty; nothing was changed")
        site.enter(order)
        _compare(order, site.read_list())
        lap("enter")
        if mode == "dry-run":
            covered = site.check_form(order.total_yen)
            site.clear_list()
            if site.read_list() != PurchaseList((), 0):
                raise SiteMismatch("the purchase list could not be cleared")
            lap("clear")
            reason = None if covered else "deposit_too_small"
            return PurchaseReport("checked", recorded=False, reason=reason, seconds=seconds)
        # Compared again on the screen that is sent, which stays open from here on.
        _compare(order, site.prepare(order.total_yen))
        lap("prepare")
        # Entering took time, and a person may have stopped purchases meanwhile.
        self._check(order, mode)
        started_at = self.clock()
        outcome, reason = self._send(order, site, started_at)
        lap("send")
        recorded = outcome == "accepted" and self._record(order, started_at)
        return PurchaseReport(outcome, recorded=recorded, reason=reason, seconds=seconds)

    def _send(
        self, order: PurchaseOrder, site: VotingSite, started_at: datetime
    ) -> tuple[Outcome, str | None]:
        """Let the list be sent at most once; from here on no failure leads to another try."""
        # Before the purchase button and not only before OK: the real site could sell at once.
        self.journal.begin_sending(order, started_at)
        outcome: Outcome = "unknown"
        try:
            outcome, reason = self._press(order, site)
        finally:
            if outcome != "accepted":
                # Also after Ctrl+C: nothing on the screen may be pressed any more, neither by
                # a person nor by signing out.
                with suppress(SiteError):
                    site.abandon()
        try:
            self.journal.finish(
                order.race_id, outcome, self.clock(), by_person=False, reason=reason
            )
        except (JournalError, ValueError, OSError):
            # Without a stored result the race stays unresolved, whatever the site said.
            return "unknown", "result_not_stored"
        return outcome, reason

    def _press(self, order: PurchaseOrder, site: VotingSite) -> tuple[Outcome, str | None]:
        try:
            site.ask_to_send(self._press_seconds(order))
        except ButtonNotPressed as exc:
            # The page ignores a person since the total was typed, so nobody has pressed it.
            # Once the page is closed, nobody can.
            try:
                site.abandon()
            except SiteError:
                return "unknown", exc.reason
            return "not_accepted", exc.reason
        except SiteError as exc:
            return "unknown", f"question_{exc.reason}"
        try:
            self._check(order, "auto", sending=True)
        except (PurchaseRefused, JournalError, ValueError, OSError) as exc:
            refused = exc.reason if isinstance(exc, PurchaseRefused) else "check_failed"
            return _not_answered(site, refused)
        try:
            receipt = site.send(self._press_seconds(order))
        except QuestionChanged as exc:
            return _not_answered(site, exc.reason)
        except SiteError as exc:
            return "unknown", f"receipt_{exc.reason}"
        return _judge(order, receipt)

    def _press_seconds(self, order: PurchaseOrder) -> float:
        left = (order.sales_close - self.send_lead - self.clock()).total_seconds()
        return min(left, _LONGEST_PRESS_SECONDS)

    def _record(self, order: PurchaseOrder, started_at: datetime) -> bool:
        try:
            # The clock can be set back meanwhile; an entry from before the sending would look
            # like another purchase, and this one would seem to be missing.
            self.record(order, max(self.clock(), started_at))
        except (ValueError, OSError, RuntimeError) as exc:
            self.journal.stop(
                f"race {order.race_id} was bought but not recorded in the ledger "
                f"({type(exc).__name__}); record it, then run purchase resume"
            )
            return False
        return True


def _not_answered(site: VotingSite, reason: str) -> tuple[Outcome, str]:
    """Settle a race whose question the system did not answer.

    A person at a visible window could have answered it, so the race counts as not bought only
    when the open question could be taken away.
    """
    try:
        site.withdraw()
    except SiteError:
        return "unknown", "question_gone"
    return "not_accepted", reason


def _judge(order: PurchaseOrder, receipt: Receipt) -> tuple[Outcome, str | None]:
    if receipt.bet_count != len(order.bets) or receipt.total_yen != order.total_yen:
        return "unknown", "receipt_differs"
    if not receipt.all_valid:
        # The site can take only some of the bets; a person has to sort that out.
        return "unknown", "receipt_has_refused_bets"
    if not receipt.deposit_fits:
        return "unknown", "deposit_differs"
    return "accepted", None


def _compare(order: PurchaseOrder, listed: PurchaseList) -> None:
    if len(listed.bets) != len(order.bets):
        raise SiteMismatch(f"the list has {len(listed.bets)} bets instead of {len(order.bets)}")
    for number, (bet, line) in enumerate(zip(order.bets, listed.bets, strict=True), start=1):
        expected = ListedBet(
            venue=order.race_id[8:10],
            weekday=order.race_date.weekday(),
            race_number=int(order.race_id[14:16]),
            bet_type=bet.bet_type,
            selection=bet.selection,
            stake_yen=bet.stake_yen,
            closes_at=line.closes_at,
        )
        different = [
            item.name
            for item in fields(ListedBet)
            if getattr(line, item.name) != getattr(expected, item.name)
        ]
        if different:
            raise SiteMismatch(
                f"line {number} of the list differs from the order in {', '.join(different)}"
            )
        if line.closes_at < order.sales_close.time():
            raise SiteMismatch("the site closes sales earlier than the order says")
    if listed.total_yen != order.total_yen:
        raise SiteMismatch("the total of the list differs from the order")
