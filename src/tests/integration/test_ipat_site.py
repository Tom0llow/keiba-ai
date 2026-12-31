"""Drive the installed Chrome through ``purchase run`` against a fake site on 127.0.0.1."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from cli import purchasing as cli_purchasing
from main import app
from models.betting.purchase_ledger import parse_ledger
from purchasing import ipat_site, windows_secret
from purchasing.credentials import IpatCredentials, save_credentials
from purchasing.journal import PurchaseJournal
from purchasing.order import parse_order
from purchasing.site import SiteError, SiteMismatch
from tests.fake_voting_site import (
    DEPOSIT_YEN,
    NUMBERS,
    QUESTION,
    RECEIPT_NUMBER,
    FakeVotingSite,
    serve_fake_voting_site,
)
from tests.purchase_fixtures import BETS, NOW, RACE_ID, ledger_bytes
from tests.reference_fixtures import ROOT

pytestmark = pytest.mark.integration

CREDENTIALS = IpatCredentials(
    inet_id=NUMBERS["inetid"],
    member_number=NUMBERS["i"],
    pin=NUMBERS["p"],
    p_ars_number=NUMBERS["r"],
)
LOOPBACK_ONLY = ("--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",)
SENT = [["単勝", [3], 1], ["馬連", [3, 7], 2], ["ワイド", [2, 7], 1], ["３連複", [1, 3, 7], 3]]


@pytest.fixture(scope="module", autouse=True)
def _chrome() -> None:
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as playwright:
        try:
            # As the driver starts it: a system that cannot sandbox Chrome skips these tests.
            playwright.chromium.launch(
                channel="chrome", chromium_sandbox=True, args=list(LOOPBACK_ONLY)
            ).close()
        except Error:
            pytest.skip("Chrome is not installed")


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch: pytest.MonkeyPatch) -> None:
    # AC-11: whatever a page or a mistake asks for, the browser reaches 127.0.0.1 only.
    monkeypatch.setattr(ipat_site, "_BROWSER_ARGUMENTS", LOOPBACK_ONLY)


@pytest.fixture
def site() -> Iterator[FakeVotingSite]:
    with serve_fake_voting_site() as value:
        yield value


class Desk:
    """The files of one PC and the command that a person runs there."""

    def __init__(self, directory: Path, site: FakeVotingSite) -> None:
        self.directory = directory
        self.config = directory / "purchase.toml"
        self.config.write_text(
            "[purchase]\n"
            'credentials_file = "credentials"\n'
            'state_dir = "state"\n'
            f'site_url = "{site.url}"\n'
            "send_lead_seconds = 20\n"
            "daily_limit_yen = 1000\n",
            encoding="utf-8",
        )
        self.ledger = directory / "ledger.jsonl"
        self.ledger.write_bytes(ledger_bytes())
        self.journal = PurchaseJournal(directory / "state")
        self.journal.enable()

    def arguments(self, mode: str) -> list[str]:
        """Return the command line of ``purchase run``."""
        options = {
            "--race": RACE_ID,
            "--sales-close": "16:08",
            "--mode": mode,
            "--ledger": str(self.ledger),
            "--purchase-config": str(self.config),
        }
        named = [part for option in options.items() for part in option]
        bets = [part for bet in BETS for part in ("--bet", bet)]
        return ["purchase", "run", *named, *bets]

    def run(self, mode: str = "auto") -> Result:
        result = CliRunner().invoke(app, self.arguments(mode))
        self.assert_nothing_private(result.output)
        return result

    def assert_nothing_private(self, output: str) -> None:
        """Look for the numbers, the deposit and the receipt in everything that was written."""
        written = [output] + [
            path.read_text(encoding="latin-1")
            for path in self.directory.rglob("*")
            if path.is_file() and path != self.config and not path.name.endswith(".lock")
        ]
        deposits = [DEPOSIT_YEN, DEPOSIT_YEN - 700, DEPOSIT_YEN - 1_400]
        amounts = [text for deposit in deposits for text in (str(deposit), f"{deposit:,}")]
        for value in (*NUMBERS.values(), *amounts, RECEIPT_NUMBER):
            assert not [text for text in written if value in text]

    @property
    def outcomes(self) -> list[str]:
        return [race.outcome for race in self.journal.sent_races()]


@pytest.fixture
def desk(tmp_path: Path, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch) -> Desk:
    def flip(data: bytes) -> bytes:
        return bytes(value ^ 0x5A for value in data)

    save_credentials(tmp_path / "credentials", CREDENTIALS, protect=flip, restrict=lambda _: None)
    monkeypatch.setattr(windows_secret, "unprotect", flip)
    monkeypatch.setattr(cli_purchasing, "_clock", lambda: NOW)
    monkeypatch.setattr(ipat_site, "_STEP_SECONDS", 3.0)
    monkeypatch.setattr(ipat_site, "_SENDING_SECONDS", 3.0)
    monkeypatch.setattr(ipat_site, "_POLL_SECONDS", 0.05)
    return Desk(tmp_path, site)


def _summary(result: Result) -> dict[str, object]:
    value = json.loads(result.stdout)
    assert isinstance(value, dict)
    return value


def test_a_purchase_without_a_person_reaches_the_ledger(desk: Desk, site: FakeVotingSite) -> None:
    result = desk.run()

    assert result.exit_code == 0, result.output
    summary = _summary(result)
    assert (summary["outcome"], summary["recorded"]) == ("accepted", True)
    assert site.typed == [
        {"inetid": NUMBERS["inetid"]},
        {name: NUMBERS[name] for name in ("i", "p", "r")},
    ]
    assert site.sent == [{"press": 1, "yen": 700, "bets": SENT}]
    ledger = parse_ledger(desk.ledger.read_bytes())
    recorded = [f"{item.bet_type}:{item.selection}:{item.stake_yen}" for item in ledger.purchases]
    assert recorded == BETS
    # Only the person's own confirmation from the morning is there.
    assert ledger.confirmations == (NOW,)

    again = desk.run()
    assert again.exit_code == 1
    assert "already_sent" in again.output
    assert len(site.sent) == 1


def test_a_dry_run_sends_nothing(desk: Desk, site: FakeVotingSite) -> None:
    before = desk.ledger.read_bytes()

    result = desk.run("dry-run")

    assert result.exit_code == 0, result.output
    assert _summary(result)["outcome"] == "checked"
    assert (site.sent, desk.outcomes, desk.ledger.read_bytes()) == ([], [], before)
    assert site.signed_out == 1


def test_bets_entered_before_a_failure_are_discarded_when_signing_out(
    desk: Desk, site: FakeVotingSite
) -> None:
    site.scenario = {"scratched": 2}

    result = desk.run()

    assert result.exit_code == 1, result.output
    assert (site.sent, site.signed_out) == ([], 1)


@pytest.mark.parametrize("scenario", [{"late_notice": True}, {"no_deposit": True}])
def test_known_messages_before_the_form_are_passed(
    desk: Desk, site: FakeVotingSite, scenario: dict[str, object]
) -> None:
    site.scenario = scenario

    result = desk.run("dry-run")

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("scenario", "message"),
    [
        ({"tampered": True}, "line 1 of the list differs"),
        ({"leftover": True}, "not empty"),
        ({"closed_line": True}, "closed or scratched"),
        ({"close": "16:07"}, "closes sales earlier"),
        ({"places": ["小倉\uff08日\uff09"]}, "racecourse is not on sale"),
        ({"closed": True}, "race is not on sale"),
        ({"scratched": 7}, "cannot be selected"),
        ({"box": True}, "another method"),
        ({"deposit": 600}, "deposit on the site is smaller"),
        ({"forgets_total": True}, "total could not be entered"),
        ({"message": "ただいまメンテナンス中です"}, "unknown message"),
        ({"native_dialog": True}, "unknown message"),
        ({"popup": True}, "opened another page"),
        ({"no_total_field": True}, "total field or the purchase button cannot be used"),
        ({"no_button": True}, "total field or the purchase button cannot be used"),
    ],
)
def test_anything_unexpected_prevents_sending(
    desk: Desk, site: FakeVotingSite, scenario: dict[str, object], message: str
) -> None:
    site.scenario = scenario

    result = desk.run()

    assert result.exit_code == 1, result.output
    assert message in " ".join(result.output.split())
    assert (site.sent, desk.outcomes) == ([], [])


@pytest.mark.parametrize("scenario", [{"no_total_field": True}, {"no_button": True}])
def test_a_dry_run_finds_a_form_that_cannot_buy(
    desk: Desk, site: FakeVotingSite, scenario: dict[str, object]
) -> None:
    site.scenario = scenario

    result = desk.run("dry-run")

    assert result.exit_code == 1, result.output
    assert "total field or the purchase button cannot be used" in " ".join(result.output.split())


def test_a_dry_run_reports_a_small_deposit(desk: Desk, site: FakeVotingSite) -> None:
    site.scenario = {"deposit": 600}

    result = desk.run("dry-run")

    assert result.exit_code == 0, result.output
    assert _summary(result)["reason"] == "deposit_too_small"
    assert "deposit does not cover the order" in result.output


def test_closing_the_window_ends_the_run_without_buying(
    desk: Desk, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_bet = ipat_site.IpatSite._set_bet
    entered: list[str] = []

    def set_bet_and_close(
        driver: ipat_site.IpatSite, type_name: str, horses: tuple[int, ...], stake_yen: int
    ) -> None:
        entered.append(type_name)
        if len(entered) == 2:
            driver._page.close()
        set_bet(driver, type_name, horses, stake_yen)

    monkeypatch.setattr(ipat_site.IpatSite, "_set_bet", set_bet_and_close)

    result = desk.run()

    assert result.exit_code == 1, result.output
    assert "the browser was closed while entering bet 2" in " ".join(result.output.split())
    # A person closed it, so the run neither starts again nor buys.
    assert (len(entered), len(site.typed)) == (2, 2)
    assert (site.sent, desk.outcomes) == ([], [])


def _expect_unresolved(desk: Desk, reason: str) -> None:
    result = desk.run()
    again = desk.run()

    assert result.exit_code == 3, result.output
    summary = _summary(result)
    assert (summary["outcome"], summary["reason"]) == ("unknown", reason)
    assert "Do not buy it again" in result.output
    assert again.exit_code == 1
    assert "unresolved_race" in again.output
    assert desk.outcomes == ["unknown"]
    assert parse_ledger(desk.ledger.read_bytes()).purchases == ()


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("lost", "receipt_unknown_screen"),
        ("none", "receipt_unknown_screen"),
        ("part", "receipt_has_refused_bets"),
    ],
)
def test_an_unclear_answer_waits_for_a_person(
    desk: Desk, site: FakeVotingSite, answer: str, reason: str
) -> None:
    site.answer = answer

    _expect_unresolved(desk, reason)

    assert {sent["press"] for sent in site.sent} == {1}


def test_a_request_that_chrome_repeats_is_noticed(desk: Desk, site: FakeVotingSite) -> None:
    site.answer = "lost once"

    _expect_unresolved(desk, "deposit_differs")

    # One press of OK arrived twice; the receipt of the second copy looks perfect.
    assert [sent["press"] for sent in site.sent] == [1, 1]


@pytest.mark.parametrize(
    ("scenario", "reason", "arrived"),
    [
        ({"question": "投票しますか?"}, "question_unknown_screen", 0),
        (
            {"question": f"{QUESTION}締切が近いため金額を変更しました。"},
            "question_unknown_screen",
            0,
        ),
        ({"question_delay": 60_000}, "question_no_answer", 0),
        ({"sells_at_once": True}, "question_no_answer", 1),
        # The known question comes, but something unread came before it.
        ({"alert_at_buy": True}, "question_unknown_screen", 0),
        ({"popup_at_buy": True}, "question_unknown_screen", 0),
    ],
)
def test_ok_is_pressed_only_after_the_known_question(
    desk: Desk, site: FakeVotingSite, scenario: dict[str, object], reason: str, arrived: int
) -> None:
    site.scenario = scenario

    _expect_unresolved(desk, reason)

    assert len(site.sent) == arrived


def test_a_late_question_is_answered(desk: Desk, site: FakeVotingSite) -> None:
    site.scenario = {"question_delay": 1_500}

    result = desk.run()

    assert result.exit_code == 0, result.output
    assert len(site.sent) == 1


def test_bets_of_somebody_else_stay_on_the_list(
    desk: Desk, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.scenario = {"leftover": True}
    answer = ipat_site.IpatSite._answer_dialog
    answered: list[str] = []

    def answer_and_note(driver: ipat_site.IpatSite, expected: str) -> None:
        answered.append(expected)
        answer(driver, expected)

    monkeypatch.setattr(ipat_site.IpatSite, "_answer_dialog", answer_and_note)

    result = desk.run()

    assert result.exit_code == 1, result.output
    assert "nothing was changed" in " ".join(result.output.split())
    # Leaving through the menu would have discarded them.
    assert (answered, site.signed_out) == ([], 0)


@pytest.mark.parametrize(("scenario", "code"), [({}, 0), ({"closed": True}, 1)])
def test_a_notice_is_reported_whatever_comes_of_the_run(
    desk: Desk, site: FakeVotingSite, scenario: dict[str, object], code: int
) -> None:
    site.scenario = {"late_notice": True, **scenario}

    result = desk.run("dry-run")

    # The notice may be the reason why the run fails afterwards.
    assert result.exit_code == code, result.output
    assert " ".join(result.output.split()).count("Sign in by hand to read it") == 1
    if code == 0:
        assert _summary(result)["notice_shown"] is True


def test_closing_the_window_while_signing_in_is_not_blamed_on_the_numbers(
    desk: Desk, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_form = ipat_site.IpatSite._open_bet_form

    def close_and_open(driver: ipat_site.IpatSite) -> None:
        driver._page.close()
        open_form(driver)

    monkeypatch.setattr(ipat_site.IpatSite, "_open_bet_form", close_and_open)

    result = desk.run()

    assert result.exit_code == 1, result.output
    assert "the browser was closed while" in " ".join(result.output.split())
    assert "by hand" not in result.output
    assert len(site.typed) <= 2


def test_a_stop_at_the_question_buys_nothing(
    desk: Desk, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = ipat_site.IpatSite.ask_to_send

    def ask_and_stop(driver: ipat_site.IpatSite, within_seconds: float) -> None:
        ask(driver, within_seconds)
        desk.journal.stop("a person")

    monkeypatch.setattr(ipat_site.IpatSite, "ask_to_send", ask_and_stop)

    result = desk.run()

    assert result.exit_code == 1, result.output
    summary = _summary(result)
    assert (summary["outcome"], summary["reason"]) == ("not_accepted", "stopped")
    assert "stopped before the last button" in result.output
    assert (site.sent, desk.outcomes) == ([], ["not_accepted"])


COVER = (
    "document.body.insertAdjacentHTML('beforeend', '<div style=\"position:fixed;inset:0\"></div>')"
)
SWAP = "document.querySelector('.dialog-body-contents').textContent = '金額を変更して送信しますか?'"
PERSON = "document.querySelector('#dialog button').click()"
ALERT = "setTimeout(() => alert('the sales close soon'), 0)"
POPUP = "window.open('about:blank')"
BUSY = "setTimeout(() => { const end = Date.now() + 4000; while (Date.now() < end); }, 0)"


@pytest.mark.parametrize(
    ("change", "scenario", "outcome", "reason", "code", "arrived"),
    [
        # The question is still there and unanswered, so nothing was bought.
        pytest.param(COVER, {}, "not_accepted", "question_changed", 1, 0, id="covered"),
        pytest.param(ALERT, {}, "not_accepted", "question_changed", 1, 0, id="alert"),
        pytest.param(POPUP, {}, "not_accepted", "question_changed", 1, 0, id="popup"),
        # The page gets to the press only after the time that it was given.
        pytest.param(BUSY, {}, "not_accepted", "question_changed", 1, 0, id="busy"),
        pytest.param(SWAP, {}, "unknown", "question_gone", 3, 0, id="another-text"),
        # With --show-window a person can be faster than the system.
        pytest.param(PERSON, {}, "unknown", "question_gone", 3, 1, id="answered-by-a-person"),
        pytest.param(
            PERSON,
            {"keeps_text": True},
            "unknown",
            "question_gone",
            3,
            1,
            id="answered-by-a-person-and-still-shown",
        ),
    ],
)
def test_ok_is_not_pressed_on_a_question_that_changed(
    desk: Desk,
    site: FakeVotingSite,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    scenario: dict[str, object],
    outcome: str,
    reason: str,
    code: int,
    arrived: int,
) -> None:
    site.scenario = scenario
    ask = ipat_site.IpatSite.ask_to_send

    def ask_and_change(driver: ipat_site.IpatSite, within_seconds: float) -> None:
        ask(driver, within_seconds)
        driver._page.evaluate(change)

    monkeypatch.setattr(ipat_site.IpatSite, "ask_to_send", ask_and_change)

    result = desk.run()

    assert result.exit_code == code, result.output
    summary = _summary(result)
    assert (summary["outcome"], summary["reason"]) == (outcome, reason)
    assert (len(site.sent), desk.outcomes) == (arrived, [outcome])


def _click_like_a_person(driver: ipat_site.IpatSite, button: str) -> None:
    # The mouse of Playwright makes events that the page cannot tell from those of a person.
    box = driver._page.locator(button).bounding_box()
    assert box is not None
    driver._page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    driver._page.keyboard.press("Enter")
    driver._page.wait_for_timeout(300)


@pytest.mark.parametrize(
    ("step", "button", "questions"),
    [
        ("prepare", "#list button:text-is('購入する')", 0),
        ("ask_to_send", "#dialog button.btn-ok", 1),
    ],
)
def test_a_person_at_the_window_cannot_buy_past_the_record(
    desk: Desk,
    site: FakeVotingSite,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    button: str,
    questions: int,
) -> None:
    original = getattr(ipat_site.IpatSite, step)
    after_the_click: list[tuple[int, int]] = []

    def do_and_click(driver: ipat_site.IpatSite, *args: object) -> object:
        result = original(driver, *args)
        _click_like_a_person(driver, button)
        shown = driver._page.locator("#dialog:visible").count()
        after_the_click.append((shown, len(site.sent)))
        return result

    monkeypatch.setattr(ipat_site.IpatSite, step, do_and_click)

    result = desk.run()

    # The click neither opened the question nor answered it; the system's own press did.
    assert result.exit_code == 0, result.output
    assert after_the_click == [(questions, 0)]
    assert (len(site.sent), site.signed_out) == (1, 1)


@pytest.mark.parametrize("change", [BUSY, ALERT, COVER], ids=["busy", "alert", "covered"])
def test_the_purchase_button_is_pressed_in_time_and_in_sight_only(
    desk: Desk, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    # The worst case: a site that sells without asking, so only this press could be stopped.
    site.scenario = {"sells_at_once": True}
    prepare = ipat_site.IpatSite.prepare

    def prepare_and_change(driver: ipat_site.IpatSite, total_yen: int) -> object:
        shown = prepare(driver, total_yen)
        driver._page.evaluate(change)
        return shown

    monkeypatch.setattr(ipat_site.IpatSite, "prepare", prepare_and_change)

    result = desk.run()

    assert result.exit_code == 1, result.output
    summary = _summary(result)
    assert (summary["outcome"], summary["reason"]) == ("not_accepted", "button_not_pressed")
    assert (site.sent, desk.outcomes) == ([], ["not_accepted"])


def test_a_message_that_opens_just_before_the_press_prevents_it(
    desk: Desk, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    look = ipat_site.IpatSite._left_known_page
    send = ipat_site.IpatSite.send

    def look_then_alert(driver: ipat_site.IpatSite) -> bool:
        left = look(driver)
        # From here on nothing but the press itself can notice the message.
        driver._page.evaluate(ALERT)
        return left

    def send_with_alert(driver: ipat_site.IpatSite, within_seconds: float) -> object:
        monkeypatch.setattr(ipat_site.IpatSite, "_left_known_page", look_then_alert)
        return send(driver, within_seconds)

    monkeypatch.setattr(ipat_site.IpatSite, "send", send_with_alert)

    result = desk.run()

    assert result.exit_code == 1, result.output
    summary = _summary(result)
    assert (summary["outcome"], summary["reason"]) == ("not_accepted", "question_changed")
    assert site.sent == []


@pytest.mark.skipif(sys.platform != "win32", reason="purchases run on Windows only")
def test_a_page_that_hangs_after_ok_ends_the_run_as_unknown(
    desk: Desk, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.scenario = {"hangs_after_sale": True}
    send = ipat_site.IpatSite.send

    def send_with_little_time(driver: ipat_site.IpatSite, within_seconds: float) -> object:
        # Well below the step timeout, which would otherwise end some of the calls first.
        monkeypatch.setattr(ipat_site, "_HANG_SECONDS", 1.0)
        return send(driver, within_seconds)

    monkeypatch.setattr(ipat_site.IpatSite, "send", send_with_little_time)

    _expect_unresolved(desk, "receipt_page_hung")

    assert len(site.sent) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="purchases run on Windows only")
def test_a_page_that_hangs_before_the_record_buys_nothing(
    desk: Desk, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare = ipat_site.IpatSite.prepare

    def hang_and_prepare(driver: ipat_site.IpatSite, total_yen: int) -> object:
        driver._page.evaluate("setTimeout(() => { for (;;) {} }, 0)")
        monkeypatch.setattr(ipat_site, "_HANG_SECONDS", 1.0)
        return prepare(driver, total_yen)

    monkeypatch.setattr(ipat_site.IpatSite, "prepare", hang_and_prepare)

    result = desk.run()

    # Too much time is gone for a second try.
    assert result.exit_code == 1, result.output
    assert "the page stopped responding while entering the total" in " ".join(result.output.split())
    assert (len(site.typed), site.sent, desk.outcomes) == (2, [], [])


@pytest.mark.skipif(sys.platform != "win32", reason="purchases run on Windows only")
def test_signing_out_of_a_page_that_hangs_does_not_delay_the_second_try(
    desk: Desk, site: FakeVotingSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    wait = ipat_site.IpatSite._wait_for_runners
    calls: list[float] = []

    def hang_at_first(driver: ipat_site.IpatSite) -> None:
        calls.append(time.monotonic())
        if len(calls) == 1:
            driver._page.evaluate("setTimeout(() => { for (;;) {} }, 0)")
            # This wait has a time limit of its own, so the step ends before the page is given up.
            driver._page.locator("#never").wait_for()
        wait(driver)

    monkeypatch.setattr(ipat_site.IpatSite, "_wait_for_runners", hang_at_first)
    monkeypatch.setattr(ipat_site, "_LONGEST_SIGN_OUT_SECONDS", 1.0)

    result = desk.run()

    assert result.exit_code == 0, result.output
    assert len(site.sent) == 1
    assert calls[1] - calls[0] < 60


def test_a_slow_sale_is_waited_for(desk: Desk, site: FakeVotingSite) -> None:
    site.answer_seconds = 2.0

    result = desk.run()

    assert result.exit_code == 0, result.output
    assert len(site.sent) == 1


def test_signing_out_never_answers_a_late_question(site: FakeVotingSite) -> None:
    site.scenario = {"question_delay": 700}
    settings = ipat_site.IpatSiteSettings(site.url, headless=True)
    with ipat_site.open_ipat_site(settings, CREDENTIALS, lambda: None) as driver:
        driver.enter(parse_order(RACE_ID, "16:08", BETS))
        driver.prepare(700)
        driver._page.set_default_timeout(200)
        # Interrupted here, the question appears while the session is being ended.
        with pytest.raises(SiteError):
            driver.ask_to_send(2.0)
        assert driver.sign_out() is False
        driver._page.wait_for_timeout(1_000)

    assert site.sent == []


def test_a_killed_process_never_sends_again(desk: Desk, site: FakeVotingSite) -> None:
    site.answer = "never"
    script = f"""
import sys
from datetime import datetime
from cli import purchasing
from main import app
from purchasing import ipat_site, windows_secret
from tests.purchase_fixtures import NOW
windows_secret.unprotect = lambda data: bytes(value ^ 0x5A for value in data)
purchasing._clock = lambda: NOW
ipat_site._BROWSER_ARGUMENTS = {LOOPBACK_ONLY!r}
app(sys.argv[1:])
"""
    environment = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    process = subprocess.Popen(
        [sys.executable, "-c", script, *desk.arguments("auto")],
        cwd=ROOT / "src",
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 60
    while not site.sent and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    process.kill()
    process.wait()

    assert len(site.sent) == 1
    site.answer = "ok"
    again = desk.run()
    assert again.exit_code == 1
    assert "unresolved_race" in again.output
    assert len(site.sent) == 1


def test_numbers_are_typed_on_the_configured_host_only(desk: Desk, site: FakeVotingSite) -> None:
    with serve_fake_voting_site() as other:
        site.member_page_url = f"{other.url}member"

        result = desk.run()

        assert result.exit_code == 1, result.output
        assert "another host" in " ".join(result.output.split())
        assert site.typed == [{"inetid": NUMBERS["inetid"]}]
        assert other.typed == []


def test_a_message_after_signing_in_is_no_reason_to_try_again(
    desk: Desk, site: FakeVotingSite
) -> None:
    site.scenario = {"message_at_once": "暗証番号に誤りがあります。"}

    result = desk.run()

    assert result.exit_code == 1, result.output
    assert "sign in by hand once" in " ".join(result.output.split())
    assert len(site.typed) == 2


@pytest.mark.parametrize(("page", "forms"), [("inet_id", 1), ("numbers", 2)])
def test_refused_numbers_are_not_sent_again(
    desk: Desk, site: FakeVotingSite, page: str, forms: int
) -> None:
    setattr(site, f"accepts_{page}", False)

    result = desk.run()

    assert result.exit_code == 1, result.output
    assert "sign in by hand once" in " ".join(result.output.split())
    # Each page was submitted once, although a run tries other failures twice.
    assert len(site.typed) == forms


def test_chrome_starts_with_its_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    from playwright.sync_api import BrowserType, Error

    seen: list[dict[str, object]] = []

    def launch(_: BrowserType, **options: object) -> None:
        seen.append(options)
        raise Error("enough for this test")

    monkeypatch.setattr(BrowserType, "launch", launch)
    settings = ipat_site.IpatSiteSettings("http://127.0.0.1:1/", headless=True)

    with pytest.raises(SiteError), ipat_site.open_ipat_site(settings, CREDENTIALS, lambda: None):
        pass

    assert [(item["channel"], item["chromium_sandbox"]) for item in seen] == [("chrome", True)]


def test_browser_errors_do_not_repeat_what_was_typed(site: FakeVotingSite) -> None:
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as playwright:
        page = playwright.chromium.launch(channel="chrome", args=list(LOOPBACK_ONLY)).new_page()
        page.goto(site.url)
        page.set_default_timeout(1000)
        # The reason for the translation: the library's own message contains the text.
        page.locator("input[name=inetid]").evaluate("field => field.disabled = true")
        with pytest.raises(Error) as raw:
            page.locator("input[name=inetid]").fill(CREDENTIALS.inet_id)
        assert CREDENTIALS.inet_id in str(raw.value)
        page.route("**/*", lambda route: route.fulfill(body='<input name="inetid" disabled>'))
        driver = ipat_site.IpatSite(page, site.url, lambda: None)
        with pytest.raises(SiteError) as caught:
            driver.sign_in(CREDENTIALS)

    text = "".join(traceback.format_exception(caught.value))
    assert "signing in" in str(caught.value)
    assert not [value for value in NUMBERS.values() if value in text]


@pytest.mark.parametrize("value", ["pw:api", ""])
@pytest.mark.parametrize(
    "name", ["DEBUG", "DEBUGP", "PWDEBUG", "DEBUG_FILE", "SELENIUM_REMOTE_URL"]
)
def test_settings_that_expose_the_numbers_are_refused(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    settings = ipat_site.IpatSiteSettings("http://127.0.0.1:1/", headless=True)

    with (
        pytest.raises(SiteMismatch, match="would expose the credentials"),
        ipat_site.open_ipat_site(settings, CREDENTIALS, lambda: None),
    ):
        pass
