"""Tests for the order of steps around the single sending of a purchase."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

from models.betting.purchase_ledger import JST, parse_ledger
from purchasing.guard import Limits, PurchaseRefused
from purchasing.journal import PurchaseJournal
from purchasing.order import PurchaseOrder, parse_order
from purchasing.site import (
    ButtonNotPressed,
    ListedBet,
    PurchaseList,
    QuestionChanged,
    Receipt,
    SiteMismatch,
    SiteUnavailable,
)
from purchasing.workflow import Mode, PurchaseReport, PurchaseWorkflow
from tests.purchase_fixtures import BETS, NOW, OTHER_RACE_ID, RACE_ID, ledger_bytes

ORDER = parse_order(RACE_ID, "16:08", BETS)
RECEIPT = Receipt(bet_count=4, total_yen=700, all_valid=True, deposit_fits=True)


class FakeSite:
    """Behave like the site; ``sends`` counts how often it sold."""

    def __init__(self, world: World) -> None:
        self._world = world
        self._bets: tuple[ListedBet, ...] = world.leftover
        self._race_id = ""
        self.closed = False

    def read_list(self) -> PurchaseList:
        self._world.steps.append("read")
        total = sum(bet.stake_yen for bet in self._bets)
        shown = PurchaseList(self._bets, total)
        return self._world.distort(shown) if self._bets else shown

    def enter(self, order: PurchaseOrder) -> None:
        self._world.steps.append("enter")
        self._race_id = order.race_id
        if self._world.enter_failures:
            raise self._world.enter_failures.pop(0)
        self._bets = tuple(
            ListedBet(
                venue="10",
                weekday=5,
                race_number=int(order.race_id[14:16]),
                bet_type=bet.bet_type,
                selection=bet.selection,
                stake_yen=bet.stake_yen,
                closes_at=time(16, 9),
            )
            for bet in order.bets
        )
        self._world.happen("entered")

    def clear_list(self) -> None:
        self._world.steps.append("clear")
        if self._world.clears:
            self._bets = ()

    def check_form(self, total_yen: int) -> bool:
        self._world.steps.append("form")
        return self._world.deposit >= total_yen

    def prepare(self, total_yen: int) -> PurchaseList:
        self._world.steps.append(f"total {total_yen}")
        if self._world.deposit < total_yen:
            raise SiteMismatch("the deposit is too small")
        # Typing the total sells nothing, so nothing is on record yet.
        assert not self._world.journal.was_sent(self._race_id)
        self._world.happen("prepared")
        shown = PurchaseList(self._bets, total_yen)
        return self._world.distort_prepared(shown)

    def ask_to_send(self, within_seconds: float) -> None:
        self._world.steps.append("ask")
        self._world.within.append(within_seconds)
        # The site could sell at this moment, so the record must be there.
        assert self._world.journal.was_sent(self._race_id)
        self._world.sends += self._world.sells_at_once
        self._world.happen("asked")

    def withdraw(self) -> None:
        self._world.steps.append("withdraw")
        if self._world.question_gone:
            raise SiteMismatch("the question was not open any more")
        self.closed = True

    def abandon(self) -> None:
        self._world.steps.append("abandon")
        self.closed = True

    def send(self, within_seconds: float) -> Receipt:
        self._world.steps.append("ok")
        self._world.within.append(within_seconds)
        assert not self.closed
        if self._world.question_changes:
            raise QuestionChanged("another message")
        self._world.sends += 1
        self._world.happen("sent")
        return self._world.receipt


class World:
    """The surroundings of one workflow, with every failure adjustable."""

    def __init__(self, directory: Path) -> None:
        self.journal = PurchaseJournal(directory)
        self.journal.enable()
        self.ledger = ledger_bytes()
        self.now = NOW
        self.leftover: tuple[ListedBet, ...] = ()
        self.enter_failures: list[Exception] = []
        self.events: dict[str, Callable[[], None]] = {}
        self.distort: Callable[[PurchaseList], PurchaseList] = lambda shown: shown
        self.distort_prepared: Callable[[PurchaseList], PurchaseList] = lambda shown: shown
        self.sells_at_once = False
        self.question_gone = False
        self.within: list[float] = []
        self.recorded_at: list[datetime] = []
        self.question_changes = False
        self.clears = True
        self.deposit = 10_000
        self.receipt = RECEIPT
        self.sign_out_failure: Exception | None = None
        self.record_failure: Exception | None = None
        self.sends = 0
        self.sessions = 0
        self.steps: list[str] = []
        self.recorded: list[PurchaseOrder] = []

    def happen(self, moment: str) -> None:
        """Do what a test has planned for this moment."""
        self.events.get(moment, lambda: None)()

    @contextmanager
    def open_site(self) -> Iterator[FakeSite]:
        self.sessions += 1
        yield FakeSite(self)
        if self.sign_out_failure is not None:
            raise self.sign_out_failure

    def record(self, order: PurchaseOrder, now: datetime) -> None:
        if self.record_failure is not None:
            raise self.record_failure
        self.recorded.append(order)
        self.recorded_at.append(now)

    def run(self, mode: Mode = "auto", order: PurchaseOrder = ORDER) -> PurchaseReport:
        return PurchaseWorkflow(
            journal=self.journal,
            read_ledger=lambda: parse_ledger(self.ledger),
            record=self.record,
            open_site=self.open_site,
            limits=Limits(5_000, 1_000, 100_000),
            send_lead=timedelta(seconds=20),
            clock=lambda: self.now,
        ).run(order, mode)

    @property
    def outcomes(self) -> list[str]:
        return [race.outcome for race in self.journal.sent_races()]


def _raise(error: BaseException) -> Callable[[], None]:
    def happen() -> None:
        raise error

    return happen


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_a_purchase_is_compared_twice_sent_once_and_recorded(world: World) -> None:
    report = world.run()

    assert (report.outcome, report.recorded, report.reason) == ("accepted", True, None)
    assert world.steps == ["read", "enter", "read", "total 700", "ask", "ok"]
    assert (world.sends, world.recorded, world.outcomes) == (1, [ORDER], ["accepted"])


def test_a_dry_run_sends_nothing_and_leaves_an_empty_list(world: World) -> None:
    report = world.run("dry-run")

    assert (report.outcome, report.recorded) == ("checked", False)
    assert world.steps == ["read", "enter", "read", "form", "clear", "read"]
    assert (world.sends, world.recorded, world.outcomes) == (0, [], [])


def test_a_dry_run_reports_a_list_that_stays(world: World) -> None:
    world.clears = False

    with pytest.raises(SiteMismatch, match="could not be cleared"):
        world.run("dry-run")


def test_a_dry_run_says_that_the_deposit_is_too_small(world: World) -> None:
    world.deposit = 600

    report = world.run("dry-run")

    assert (report.outcome, report.reason) == ("checked", "deposit_too_small")


def test_every_step_is_timed_including_signing_in(world: World) -> None:
    assert list(world.run("dry-run").seconds) == ["sign_in", "enter", "clear"]
    assert list(world.run().seconds) == ["sign_in", "enter", "prepare", "send"]


def test_a_dry_run_needs_no_permission(world: World) -> None:
    world.journal.disable()

    assert world.run("dry-run").outcome == "checked"


@pytest.mark.parametrize(
    ("mode", "switch"),
    [
        ("auto", "disabled"),
        ("auto", "stopped"),
        ("auto", "unresolved_race"),
        ("dry-run", "stopped"),
        ("dry-run", "unresolved_race"),
    ],
)
def test_the_site_is_not_opened_while_a_switch_is_off(
    world: World, mode: Mode, switch: str
) -> None:
    if switch == "disabled":
        world.journal.disable()
    elif switch == "stopped":
        world.journal.stop("a person")
    else:
        world.journal.begin_sending(parse_order(OTHER_RACE_ID, "15:33", BETS), NOW)

    with pytest.raises(PurchaseRefused) as caught:
        world.run(mode)

    assert caught.value.reason == switch
    assert world.sessions == 0


def _change_line(**changes: object) -> Callable[[PurchaseList], PurchaseList]:
    def distort(shown: PurchaseList) -> PurchaseList:
        line = replace(shown.bets[1], **changes)  # type: ignore[arg-type]
        return replace(shown, bets=(shown.bets[0], line, *shown.bets[2:]))

    return distort


@pytest.mark.parametrize(
    "distort",
    [
        _change_line(venue="06"),
        _change_line(weekday=6),
        _change_line(race_number=1),
        _change_line(bet_type="quinella_place"),
        _change_line(selection="03-08"),
        _change_line(stake_yen=2_000),
        _change_line(closes_at=time(16, 7)),
        lambda shown: replace(shown, bets=shown.bets[:3]),
        lambda shown: replace(shown, bets=(*shown.bets, shown.bets[0])),
        lambda shown: replace(shown, bets=(shown.bets[1], shown.bets[0], *shown.bets[2:])),
        lambda shown: replace(shown, total_yen=800),
    ],
)
@pytest.mark.parametrize("reading", ["distort", "distort_prepared"])
def test_any_difference_from_the_order_prevents_sending(
    world: World, distort: Callable[[PurchaseList], PurchaseList], reading: str
) -> None:
    # The first reading follows the entry; the second is the screen that is sent.
    setattr(world, reading, distort)

    with pytest.raises(SiteMismatch):
        world.run()

    assert (world.sends, world.sessions, world.outcomes) == (0, 1, [])


def test_a_difference_is_named(world: World) -> None:
    world.distort = _change_line(selection="03-08", stake_yen=100)

    with pytest.raises(SiteMismatch, match=r"line 2 .* in selection, stake_yen$"):
        world.run()


def test_bets_left_by_someone_else_are_neither_sent_nor_deleted(world: World) -> None:
    world.leftover = (ListedBet("06", 5, 1, "win", "01", 100, time(10, 0)),)

    with pytest.raises(SiteMismatch, match="not empty"):
        world.run()

    assert world.steps == ["read"]


def test_a_small_deposit_is_found_before_sending(world: World) -> None:
    world.deposit = 600

    with pytest.raises(SiteMismatch, match="deposit"):
        world.run()

    assert (world.sends, world.outcomes) == (0, [])


@pytest.mark.parametrize("moment", ["entered", "prepared"])
@pytest.mark.parametrize("reason", ["too_late", "stopped", "ledger_unconfirmed", "day_limit"])
def test_conditions_are_checked_again_just_before_sending(
    world: World, reason: str, moment: str
) -> None:
    def change() -> None:
        if reason == "too_late":
            world.now = datetime(2026, 12, 26, 16, 7, 40, tzinfo=JST)
        elif reason == "stopped":
            world.journal.stop("a person")
        elif reason == "ledger_unconfirmed":
            world.ledger = ledger_bytes(confirmed=NOW - timedelta(days=1))
        else:
            world.ledger = ledger_bytes(f"{OTHER_RACE_ID}:win:01:400")

    world.events[moment] = change

    with pytest.raises(PurchaseRefused) as caught:
        world.run()

    assert caught.value.reason == reason
    assert (world.sends, world.outcomes) == (0, [])


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda world: world.journal.stop("a person"), "stopped"),
        (lambda world: world.journal.disable(), "disabled"),
        (lambda world: setattr(world, "now", ORDER.sales_close), "too_late"),
        (lambda world: setattr(world, "ledger", b"damaged"), "check_failed"),
        (
            lambda world: setattr(world, "ledger", ledger_bytes(f"{OTHER_RACE_ID}:win:01:400")),
            "day_limit",
        ),
    ],
)
def test_a_condition_that_fails_at_the_question_means_not_bought(
    world: World, change: Callable[[World], None], reason: str
) -> None:
    world.events["asked"] = lambda: change(world)

    report = world.run()

    assert (report.outcome, report.reason) == ("not_accepted", reason)
    assert (world.sends, world.outcomes, world.recorded) == (0, ["not_accepted"], [])
    assert "withdraw" in world.steps
    # Other races go on, but this one is over.
    world.events.clear()
    world.journal.resume()
    world.journal.enable()
    world.ledger, world.now = ledger_bytes(), NOW
    with pytest.raises(PurchaseRefused, match="already_sent"):
        world.run()
    assert world.run(order=parse_order(OTHER_RACE_ID, "15:33", BETS)).outcome == "accepted"
    assert world.sends == 1


@pytest.mark.parametrize(("before_deadline", "within"), [(60.0, 2.0), (1.5, 1.5)])
@pytest.mark.parametrize(("moment", "expected"), [("prepared", 0), ("asked", 1)])
def test_a_busy_page_gets_little_time_to_press_a_button(
    world: World, before_deadline: float, within: float, moment: str, expected: int
) -> None:
    def pass_time() -> None:
        world.now = ORDER.sales_close - timedelta(seconds=20 + before_deadline)

    world.events[moment] = pass_time

    assert world.run().outcome == "accepted"
    # First the purchase button, then OK.
    assert world.within == [2.0] * expected + [within] * (2 - expected)


def test_a_clock_that_is_set_back_does_not_make_the_entry_look_older(world: World) -> None:
    def set_back() -> None:
        world.now = NOW - timedelta(seconds=1)

    world.events["sent"] = set_back

    assert world.run().recorded
    assert world.recorded_at == [NOW]


def test_an_unanswered_question_means_not_bought(world: World) -> None:
    world.question_changes = True

    report = world.run()

    assert (report.outcome, report.reason) == ("not_accepted", "question_changed")
    assert (world.sends, world.outcomes) == (0, ["not_accepted"])


@pytest.mark.parametrize("cause", ["stop", "change"])
def test_a_question_that_somebody_may_have_answered_is_no_certain_end(
    world: World, cause: str
) -> None:
    world.question_changes = cause == "change"
    if cause == "stop":
        world.events["asked"] = lambda: world.journal.stop("a person")
    world.question_gone = True

    report = world.run()

    assert (report.outcome, report.reason) == ("unknown", "question_gone")
    assert world.outcomes == ["unknown"]


def test_a_purchase_button_that_was_not_pressed_means_not_bought(world: World) -> None:
    world.events["asked"] = _raise(ButtonNotPressed("too late"))

    report = world.run()

    assert (report.outcome, report.reason) == ("not_accepted", "button_not_pressed")
    assert "abandon" in world.steps
    assert "ok" not in world.steps
    # Other races can still be bought.
    world.events.clear()
    assert world.run(order=parse_order(OTHER_RACE_ID, "15:33", BETS)).outcome == "accepted"


def test_a_page_that_stays_open_leaves_the_outcome_open(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: FakeSite) -> None:
        raise SiteUnavailable("the page did not close")

    world.events["asked"] = _raise(ButtonNotPressed("too late"))
    monkeypatch.setattr(FakeSite, "abandon", fail)

    report = world.run()

    assert (report.outcome, report.reason) == ("unknown", "button_not_pressed")


@pytest.mark.parametrize("sells_at_once", [False, True])
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (SiteUnavailable("nothing appeared"), "question_no_answer"),
        (SiteMismatch("another text"), "question_unknown_screen"),
    ],
)
def test_without_the_known_question_ok_is_not_pressed(
    world: World, error: Exception, reason: str, sells_at_once: bool
) -> None:
    world.sells_at_once = sells_at_once
    world.events["asked"] = _raise(error)

    report = world.run()

    assert (report.outcome, report.reason) == ("unknown", reason)
    assert "ok" not in world.steps
    with pytest.raises(PurchaseRefused, match="unresolved_race"):
        world.run()
    assert world.sends == int(sells_at_once)


def test_a_failure_before_sending_is_tried_once_more(world: World) -> None:
    world.enter_failures = [SiteUnavailable("slow")]

    assert world.run().outcome == "accepted"
    assert (world.sessions, world.sends) == (2, 1)


def test_the_second_failure_and_every_mismatch_end_the_run(world: World) -> None:
    world.enter_failures = [SiteUnavailable("slow"), SiteUnavailable("slow")]
    with pytest.raises(SiteUnavailable):
        world.run()
    assert world.sessions == 2

    world.enter_failures = [SiteMismatch("another screen")]
    with pytest.raises(SiteMismatch):
        world.run()
    assert (world.sessions, world.sends) == (3, 0)


def test_no_second_try_after_the_deadline(world: World) -> None:
    def fail() -> None:
        world.now = datetime(2026, 12, 26, 16, 7, 50, tzinfo=JST)
        raise SiteUnavailable("slow")

    world.events["entered"] = fail

    with pytest.raises(PurchaseRefused, match="too_late"):
        world.run()

    assert world.sessions == 1


@pytest.mark.parametrize(
    ("receipt", "error", "reason"),
    [
        (RECEIPT, SiteUnavailable("connection lost"), "receipt_no_answer"),
        (RECEIPT, SiteMismatch("another screen"), "receipt_unknown_screen"),
        # The site took only some of the bets.
        (replace(RECEIPT, all_valid=False), None, "receipt_has_refused_bets"),
        (replace(RECEIPT, bet_count=3), None, "receipt_differs"),
        (replace(RECEIPT, total_yen=600), None, "receipt_differs"),
        # Chrome repeated the request, and the site sold twice.
        (replace(RECEIPT, deposit_fits=False), None, "deposit_differs"),
    ],
)
def test_after_ok_nothing_is_repeated_and_all_races_wait(
    world: World, receipt: Receipt, error: Exception | None, reason: str
) -> None:
    world.receipt = receipt
    if error is not None:
        world.events["sent"] = _raise(error)

    report = world.run()

    assert (report.outcome, report.reason) == ("unknown", reason)
    for order in (ORDER, parse_order(OTHER_RACE_ID, "15:33", BETS)):
        with pytest.raises(PurchaseRefused) as caught:
            world.run(order=order)
        assert caught.value.reason == "unresolved_race"
    assert (world.sends, world.sessions, world.recorded) == (1, 1, [])


@pytest.mark.parametrize(
    ("moment", "outcomes", "sends"),
    [("entered", [], 0), ("prepared", [], 0), ("asked", ["unknown"], 0), ("sent", ["unknown"], 1)],
)
def test_an_interrupted_run_never_leads_to_a_second_sending(
    world: World, moment: str, outcomes: list[str], sends: int
) -> None:
    world.events[moment] = _raise(KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        world.run()
    assert (world.sends, world.outcomes) == (sends, outcomes)
    # From the purchase button on, signing out must not find a question to answer.
    assert ("abandon" in world.steps) == bool(outcomes)

    world.events.clear()
    if outcomes:
        with pytest.raises(PurchaseRefused, match="unresolved_race"):
            world.run()
        assert world.sends == sends
    else:
        assert world.run().outcome == "accepted"
        assert world.sends == 1


def test_a_failed_sign_out_does_not_hide_the_purchase(world: World) -> None:
    world.sign_out_failure = SiteUnavailable("slow")

    report = world.run()

    assert (report.outcome, report.recorded) == ("accepted", True)
    assert (world.sends, world.sessions) == (1, 1)


def test_an_unrecorded_purchase_stops_everything(world: World) -> None:
    world.record_failure = OSError("disk full")

    report = world.run()

    assert (report.outcome, report.recorded) == ("accepted", False)
    assert world.journal.stop_reason is not None
    assert RACE_ID in world.journal.stop_reason


def test_a_result_that_cannot_be_stored_stays_unresolved(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(PurchaseJournal, "finish", fail)

    assert world.run().outcome == "unknown"
    assert (world.recorded, world.outcomes) == ([], ["unknown"])
