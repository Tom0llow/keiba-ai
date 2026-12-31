"""Operate the PC voting site of JRA (Soku-PAT) in Chrome.

The site has no public interface, so this module reads and uses its screens as a person does.
It clicks only what is named here and stops at anything else. Playwright repeats typed text in
its error messages, so none of its errors leaves this module.
"""

from __future__ import annotations

import _thread
import logging
import os
import re
import threading
import time as clock
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import time
from functools import wraps
from typing import TYPE_CHECKING, Concatenate, Final, Literal, cast
from urllib.parse import urlsplit

from models.betting.purchase_ledger import LedgerBetType
from purchasing.credentials import IpatCredentials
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
)

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

_VENUES: Final = {
    "01": "札幌",
    "02": "函館",
    "03": "福島",
    "04": "新潟",
    "05": "東京",
    "06": "中山",
    "07": "中京",
    "08": "京都",
    "09": "阪神",
    "10": "小倉",
}
_WEEKDAYS: Final = "月火水木金土日"
_BET_TYPES: Final[dict[LedgerBetType, str]] = {
    "win": "単勝",
    "quinella": "馬連",
    "quinella_place": "ワイド",
    "trio": "3連複",
}
_BASIC_METHOD: Final = "通常"
_LINE: Final = re.compile(
    r"(?P<venue>\D+?)\((?P<weekday>.)\)(?P<race>\d{1,2})R"
    r"(?P<type>単勝|馬連|ワイド|3連複)(?:通常)?締切時刻:(?P<close>\d{1,2}:\d{2})"
)
# The whole question, in the form of _normalize. Nothing is bought after any other text.
_QUESTION: Final = (
    "投票内容と金額を送信してもよろしいですか?投票成立後は取消・変更は出来ません。"
    "※加入者番号、暗証番号及びP-ARS番号も併せて送信します。"
)
_CLEAR_TEXT: Final = "投票内容を全て削除します"
_DEPOSIT_TEXT: Final = "入金指示"
_DISCARD_TEXT: Final = "購入予定リストの内容をすべて破棄して"
_EMPTY_TEXT: Final = "投票内容がありません"
_RECEIVED_TEXT: Final = "お客様の投票を受け付けました"

# Counts native messages inside the page. The press looks at the count in the same step, so a
# message that opens just before it, and is dismissed meanwhile, cannot be overlooked.
_COUNT_NATIVE_MESSAGES: Final = """(() => {
  window.nativeMessages = 0;
  for (const name of ["alert", "confirm", "prompt"]) {
    const show = window[name];
    window[name] = (...words) => { window.nativeMessages += 1; return show.apply(window, words); };
  }
})()"""

# Keeps clicks and keys of a person away from the page, or lets them through again. From the
# total on they could buy without a record. Closing the window still works.
_SHIELD: Final = """(on) => {
  window.personShield?.abort();
  if (!on) return;
  window.personShield = new AbortController();
  const swallow = (event) => {
    if (!event.isTrusted) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  };
  for (const type of ["pointerdown", "pointerup", "mousedown", "mouseup", "click", "dblclick",
                      "auxclick", "touchstart", "touchend", "keydown", "keypress", "keyup"]) {
    const options = {capture: true, passive: false, signal: window.personShield.signal};
    window.addEventListener(type, swallow, options);
  }
}"""

_ON_TOP: Final = """(button) => {
  const box = button.getBoundingClientRect();
  const top = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
  return top !== null && button.contains(top);
}"""

# Pressed inside the page, because the shield takes every other click for one of a person.
_PRESS_PURCHASE: Final = f"""(buttons, latest) => {{
  if (window.nativeMessages || buttons.length !== 1 || buttons[0].disabled) return false;
  buttons[0].scrollIntoView({{block: "center"}});
  if (!({_ON_TOP})(buttons[0]) || Date.now() > latest) return false;
  buttons[0].click();
  return true;
}}"""

# Compares the whole question and acts on it in one go. A click that waits for the button could
# land on another message, or after the last check has lost its meaning.
_ANSWER: Final = """(dialogs, [question, action, latest]) => {
  if (dialogs.length !== 1) return "count";
  const text = dialogs[0].querySelector(".dialog-body-contents");
  const button = dialogs[0].querySelector("button.btn-ok");
  if (!text || !button || button.disabled) return "form";
  if (text.innerText.normalize("NFKC").replace(/\\s+/g, "") !== question) return "text";
  // Somebody has answered already: the message may still be closing.
  if (document.querySelector(".ipat-loading")) return "sending";
  if (action === "withdraw") { dialogs[0].remove(); return "ready"; }
  if (!(ON_TOP)(button)) return "covered";
  if (action === "press" && window.nativeMessages) return "message";
  // A busy page gets here late.
  if (action === "press" && Date.now() > latest) return "late";
  if (action === "press") button.click();
  return "ready";
}""".replace("ON_TOP", _ON_TOP)

_STEP_SECONDS: Final = 10.0
_SENDING_SECONDS: Final = 60.0
_SIGN_OUT_SECONDS: Final = 3.0
_LONGEST_SIGN_OUT_SECONDS: Final = 15.0
_POLL_SECONDS: Final = 0.2
_SETTLE_SECONDS: Final = 0.5
_FOREIGN_READINGS: Final = 5
# More than any step takes. Without it a page that hangs would never give the locks back, because
# Playwright waits without end for an answer to most of its questions.
_HANG_SECONDS: Final = 180.0
# The first four make Playwright write every typed text to the output or a file, DEBUGP even when
# it is empty; the last one makes it use a browser on another machine.
_UNSAFE_VARIABLES: Final = ("DEBUG", "DEBUGP", "PWDEBUG", "DEBUG_FILE", "SELENIUM_REMOTE_URL")
_BROWSER_CHANNEL: Final = "chrome"
_CLOSED_ERROR: Final = "TargetClosedError"

# Tests add a rule that keeps the browser away from every other host.
_BROWSER_ARGUMENTS: Final[tuple[str, ...]] = ()
_DIALOG = "[role=dialog]:visible:has(button.btn-ok)"
_DIALOG_TEXT = ".dialog-body-contents"
_LIST = ".ipat-vote-list-inner:visible"
_RUNNERS = "input[type=checkbox][id^=no]"
_TOTAL_INPUT = "input[ng-model='vm.cAmountTotal']"


@dataclass(frozen=True)
class IpatSiteSettings:
    """Where the site is and how the browser runs.

    Attributes:
        url: Address of the first sign-in page; credentials are typed on its host only.
        headless: Whether the browser window stays invisible.
    """

    url: str
    headless: bool


class _PageHungError(Exception):
    """The page has not answered within the time limit."""


@contextmanager
def _time_limit(seconds: float) -> Iterator[None]:
    """End the block like Ctrl+C when it takes too long; it must run in the main thread.

    The page still does not answer afterwards, so it can only be closed.
    """
    expired = threading.Event()

    def interrupt() -> None:
        expired.set()
        _thread.interrupt_main()

    timer = threading.Timer(seconds, interrupt)
    timer.daemon = True
    timer.start()
    try:
        yield
    except KeyboardInterrupt:
        if not expired.is_set():
            raise
        # asyncio would print the end of Playwright's connection as an exception.
        logging.getLogger("asyncio").setLevel(logging.CRITICAL)
        raise _PageHungError from None
    finally:
        timer.cancel()


def _translate[**P, R](
    method: Callable[Concatenate[IpatSite, P], R],
) -> Callable[Concatenate[IpatSite, P], R]:
    """Limit the time and replace every Playwright error by one that repeats nothing."""

    @wraps(method)
    def wrapper(self: IpatSite, /, *args: P.args, **kwargs: P.kwargs) -> R:
        from playwright.sync_api import Error

        try:
            with _time_limit(_HANG_SECONDS):
                return method(self, *args, **kwargs)
        except _PageHungError:
            self._hung = True
            # Too much time is gone for another try.
            raise SiteMismatch(
                f"the page stopped responding while {self.step}", "page_hung"
            ) from None
        except Error as exc:
            # Not chained: the original message can contain what was typed.
            name = type(exc).__name__
        if self._page.is_closed() or name == _CLOSED_ERROR:
            # Perhaps a person closed it to prevent the purchase, so this is no reason to retry.
            raise SiteMismatch(f"the browser was closed while {self.step}", "window_closed")
        raise SiteUnavailable(f"no answer while {self.step} ({name})")

    return wrapper


@contextmanager
def open_ipat_site(
    settings: IpatSiteSettings, credentials: IpatCredentials, on_notice: Callable[[], None]
) -> Iterator[IpatSite]:
    """Start a browser with an empty profile, sign in, and always sign out and close it.

    ``on_notice`` is called as soon as a notice of the site is closed unread, because the run
    can still fail afterwards, perhaps for the reason that the notice gives.

    Raises:
        SiteError: If the browser cannot start or signing in fails.
    """
    from playwright.sync_api import Error, sync_playwright

    if any(name in os.environ for name in _UNSAFE_VARIABLES):
        raise SiteMismatch(
            f"unset {', '.join(_UNSAFE_VARIABLES)}: they would expose the credentials"
        )
    failure = None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                channel=_BROWSER_CHANNEL,
                headless=settings.headless,
                # Playwright turns the sandbox off unless told otherwise. This browser types the
                # numbers, and a page that breaks out of it could decrypt the stored ones.
                chromium_sandbox=True,
                args=[
                    *_BROWSER_ARGUMENTS,
                    *([] if settings.headless else ["--start-maximized"]),
                ],
            )
            try:
                # A person who watches should see the whole page, so it follows the window.
                context = (
                    browser.new_context(locale="ja-JP", viewport={"width": 1280, "height": 1000})
                    if settings.headless
                    else browser.new_context(locale="ja-JP", no_viewport=True)
                )
                context.set_default_timeout(_STEP_SECONDS * 1000)
                site = IpatSite(context.new_page(), settings.url, on_notice)
                site.sign_in(credentials)
                try:
                    yield site
                finally:
                    site.sign_out()
            finally:
                with suppress(Error):
                    browser.close()
    except Error as exc:
        failure = type(exc).__name__
    if failure == _CLOSED_ERROR:
        raise SiteMismatch(f"{_BROWSER_CHANNEL} was closed", "window_closed")
    if failure is not None:
        raise SiteUnavailable(f"{_BROWSER_CHANNEL} cannot start or has stopped ({failure})")


class IpatSite:
    """A session of the PC voting site; use ``open_ipat_site`` to get one."""

    def __init__(self, page: Page, url: str, on_notice: Callable[[], None]) -> None:
        from playwright.sync_api import Error

        self._on_notice = on_notice
        self._notice_told = False
        self._page = page
        self._error = Error
        self._url = url
        self._host = urlsplit(url).netloc
        self._native_dialog = False
        self._deposit = 0
        self._total = 0
        # From the total until the receipt a press on the page can mean buying.
        self._buying = False
        self._hung = False
        # Bets that were on the list before are not this program's to delete.
        self._entered = False
        # What the site is being used for now; it tells a person where a failure happened.
        self.step = "opening the site"
        # A native dialog is not part of the known screens; dismissing it changes nothing.
        page.on("dialog", self._refuse_native_dialog)
        page.add_init_script(_COUNT_NATIVE_MESSAGES)

    @_translate
    def sign_in(self, credentials: IpatCredentials) -> None:
        """Type the four numbers and reach the voting menu.

        Once the first number is submitted no failure counts as temporary: sending wrong
        numbers again could lock the membership.
        """
        page = self._page
        page.goto(self._url)
        self.step = "signing in"
        self._type_secret("input[name=inetid]", credentials.inet_id)
        problem = "no answer"
        try:
            page.locator("a[title=ログイン]").first.click()
            self._type_secret("input[name=i]", credentials.member_number)
            self._type_secret("input[name=p]", credentials.pin)
            self._type_secret("input[name=r]", credentials.p_ars_number)
            page.locator("a[title=ネット投票メニューへ]").first.click()
            self._open_bet_form()
            return
        except SiteError as exc:
            problem = str(exc)
        except self._error:
            pass
        if self._page.is_closed():
            raise SiteMismatch(f"the browser was closed while {self.step}", "window_closed")
        raise SiteMismatch(
            f"signing in failed after a number was sent ({problem}); sign in by hand once to "
            "see why before trying again"
        )

    def _open_bet_form(self) -> None:
        page = self._page
        self.step = "opening the bet form"
        form = page.locator(".places:visible")
        end = clock.monotonic() + 2 * _STEP_SECONDS
        # An important notice can replace the menu, or even the form, a moment after it has
        # appeared; go on only once the form has stayed.
        while not self._stays_visible(form):
            if self._native_dialog:
                raise SiteMismatch("an unknown message appeared after signing in")
            dialog = page.locator(_DIALOG)
            if dialog.count():
                if _DEPOSIT_TEXT not in _normalize(dialog.first.inner_text()):
                    raise SiteMismatch("an unknown message appeared after signing in")
                # Without a deposit bets can still be entered; prepare decides later.
                self._answer_dialog(_DEPOSIT_TEXT)
            notice = page.locator(".announce button[ui-sref=home]:visible")
            for button in (notice, page.locator("button[ui-sref='bet.basic']:visible")):
                if button.count():
                    if button is notice and not self._notice_told:
                        self._notice_told = True
                        self._on_notice()
                    with suppress(self._error):
                        button.click(timeout=1000)
                    break
            if clock.monotonic() > end:
                raise SiteUnavailable("the bet form did not open after signing in")
            page.wait_for_timeout(_POLL_SECONDS * 1000)
        self._require_known_screen()

    def _stays_visible(self, element: Locator) -> bool:
        if element.count() == 0:
            return False
        self._page.wait_for_timeout(_SETTLE_SECONDS * 1000)
        return element.count() > 0

    @_translate
    def read_list(self) -> PurchaseList:
        """Open the purchase list, read it and close it again."""
        self.step = "reading the purchase list"
        self._open_list()
        shown = self._read_settled_list()
        self._close_list()
        return shown

    @_translate
    def enter(self, order: PurchaseOrder) -> None:
        """Choose the race and set each bet with the basic method."""
        page = self._page
        self.step = "choosing the race"
        self._entered = True
        venue = _VENUES[order.race_id[8:10]]
        weekday = _WEEKDAYS[order.race_date.weekday()]
        race = int(order.race_id[14:16])
        place = page.locator(".places button:visible").filter(
            has=page.locator(".place-name span", has_text=re.compile(rf"^{venue}\W{weekday}\W$"))
        )
        if place.count() != 1:
            raise SiteMismatch("the racecourse is not on sale")
        place.click()
        button = page.locator(".races button:visible").filter(
            has=page.locator(".race-no span.text", has_text=re.compile(rf"^{race}$"))
        )
        if button.count() != 1 or button.is_disabled():
            raise SiteMismatch("the race is not on sale")
        button.click()
        self._wait_for_runners()
        for number, bet in enumerate(order.bets, start=1):
            self.step = f"entering bet {number}"
            self._set_bet(_BET_TYPES[bet.bet_type], bet.horse_numbers, bet.stake_yen)
            # The number on the list button grows once the site has taken the bet.
            page.locator("button.btn-vote-list:visible .badge").filter(
                has_text=re.compile(rf"^\s*{number}\s*$")
            ).wait_for()

    @_translate
    def clear_list(self) -> None:
        """Delete every line through the list's own command."""
        self.step = "clearing the purchase list"
        self._open_list()
        box = self._page.locator(_LIST)
        box.get_by_text("全て削除", exact=True).first.click()
        self._answer_dialog(_CLEAR_TEXT)
        box.get_by_text(_EMPTY_TEXT).wait_for()
        self._close_list()

    @_translate
    def check_form(self, total_yen: int) -> bool:
        """Check that the total field and the purchase button can be used."""
        self.step = "checking the purchase form"
        self._open_list()
        self._read_settled_list()
        covered = self._read_deposit() >= total_yen
        self._require_form()
        self._close_list()
        return covered

    @_translate
    def prepare(self, total_yen: int) -> PurchaseList:
        """Open the list, type the total and read the list again; it stays open."""
        self.step = "entering the total"
        self._open_list()
        self._read_settled_list()
        if self._read_deposit() < total_yen:
            raise SiteMismatch("the deposit on the site is smaller than the order")
        # Found now, a button that cannot be used does not leave a race on record.
        self._require_form()
        self._page.evaluate(_SHIELD, True)
        self._buying = True
        self._total_field().fill(str(total_yen))
        shown = self._read_settled_list()
        # The receipt is compared with this, so it is read once the screen has settled.
        self._deposit, self._total = self._read_deposit(), total_yen
        # Read last: drawing the list again would have emptied the field.
        if self._total_field().input_value() != str(total_yen):
            raise SiteMismatch("the total could not be entered")
        self._require_known_screen()
        return shown

    @_translate
    def ask_to_send(self, within_seconds: float) -> None:
        """Press the purchase button once and wait for the known question."""
        self.step = "pressing the purchase button"
        latest = clock.time() + within_seconds
        while not self._purchase_button().evaluate_all(_PRESS_PURCHASE, latest * 1000):
            if clock.time() > latest:
                raise ButtonNotPressed("the purchase button could not be pressed in time")
            self._page.wait_for_timeout(_POLL_SECONDS * 1000)
        self._page.locator(_DIALOG).first.wait_for()
        end = clock.monotonic() + _STEP_SECONDS
        # The question moves in, perhaps before its text is there; it can be answered once it
        # has stayed in place.
        while not (self._act("look") and self._stays_answerable()):
            if clock.monotonic() > end:
                self._require_question()
                raise SiteUnavailable("the question could not be answered")
            self._page.wait_for_timeout(_POLL_SECONDS * 1000)
        self._require_question()
        self._require_same_page()

    @_translate
    def withdraw(self) -> None:
        """Remove the unanswered question from the page and close the page."""
        self.step = "taking the question away"
        if not self._act("withdraw"):
            raise SiteMismatch("the question was not open any more")
        self.abandon()

    @_translate
    def abandon(self) -> None:
        """Close the page, so that nothing on it can be pressed."""
        self.step = "closing the page"
        self._page.close()
        if not self._page.is_closed():
            raise SiteUnavailable("the page did not close")

    @_translate
    def send(self, within_seconds: float) -> Receipt:
        """Press OK once, or not at all when the page is too late, and read the receipt."""
        self.step = "sending"
        # Fixed before the first look: a busy page can take up the time in either step.
        latest = clock.time() + within_seconds
        # Looking first lets the browser report a message or a page that has just opened.
        if not self._act("look") or self._left_known_page():
            raise QuestionChanged("something else appeared at the question; OK was not pressed")
        if not self._act("press", latest):
            raise QuestionChanged("the known question was not on top; OK was not pressed")
        self.step = "waiting for the receipt"
        end = clock.monotonic() + _SENDING_SECONDS
        earlier, readings = "", 0
        while self._page.locator(_LIST).get_by_text(_RECEIVED_TEXT).count() == 0:
            message = self._read_foreign_message()
            readings = readings + 1 if message and message == earlier else 0
            earlier = message
            # Closing the page now could cut off the request, so one reading is not enough.
            if self._native_dialog or readings >= _FOREIGN_READINGS:
                raise SiteMismatch("an unknown message appeared after sending")
            if clock.monotonic() > end:
                raise SiteUnavailable("the site did not show a receipt")
            self._page.wait_for_timeout(_POLL_SECONDS * 1000)
        receipt = self._read_receipt()
        self._require_known_screen()
        self._buying = False
        return receipt

    def sign_out(self) -> bool:
        """Sign out through the menu and return whether the site confirmed it.

        A failure is not an error: closing the browser forgets the session here as well. While
        a message on the page could mean buying, nothing is pressed at all.
        """
        if self._buying or self._hung:
            return False
        # The page may be hanging already, and another try would then start too late.
        with (
            suppress(self._error, SiteError, _PageHungError),
            _time_limit(_LONGEST_SIGN_OUT_SECONDS),
        ):
            page = self._page
            page.evaluate(_SHIELD, False)
            page.set_default_timeout(_SIGN_OUT_SECONDS * 1000)
            box = page.locator(_LIST)
            close = box.get_by_role("button", name="閉じる", exact=True)
            if close.count():
                close.click()
            link = page.get_by_text("ログアウト", exact=True).locator("visible=true")
            if link.count() == 0:
                page.locator("a[ui-sref=home]:visible", has_text="投票メニュー").click()
                dialog = page.locator(_DIALOG)
                link.or_(dialog).first.wait_for()
                if dialog.count():
                    # After a failure the list can still hold bets; leaving discards them.
                    if not self._entered:
                        return False
                    self._answer_dialog(_DISCARD_TEXT)
            link.last.click()
            self._answer_dialog("ログアウトしますか")
            page.get_by_text("ご利用ありがとうございました").wait_for()
            return True
        return False

    def _type_secret(self, selector: str, value: str) -> None:
        field = self._page.locator(selector)
        field.wait_for()
        # The page's own script runs once it has loaded; what is pressed earlier can get lost.
        self._page.wait_for_load_state("load")
        # The page can have moved; check where it is right before typing.
        address = urlsplit(self._page.url)
        if (address.scheme, address.netloc) != (urlsplit(self._url).scheme, self._host):
            raise SiteMismatch("the sign-in page is on another host")
        field.fill(value)

    def _set_bet(self, type_name: str, horses: tuple[int, ...], stake_yen: int) -> None:
        page = self._page
        types = page.locator("#bet-basic-type")
        names = [_normalize(text) for text in types.locator("option").all_inner_texts()]
        if names.count(type_name) != 1:
            raise SiteMismatch("the bet type is not on sale")
        types.select_option(index=names.index(type_name))
        self._wait_for_runners()
        method = page.locator("#bet-basic-method")
        if type_name != _BET_TYPES["win"]:
            chosen = _normalize(method.locator("option:checked").inner_text())
            if chosen != _BASIC_METHOD:
                raise SiteMismatch("another method than the basic one is selected")
        for horse in horses:
            box = page.locator(f"#no{horse}")
            if box.count() != 1 or box.is_disabled():
                raise SiteMismatch("a horse of the order cannot be selected")
            page.locator(f"label[for=no{horse}]").click()
            if not box.is_checked():
                raise SiteMismatch("a horse of the order could not be selected")
        page.locator(".selection-amount input").fill(str(stake_yen // 100))
        # If the runners were drawn again meanwhile, some of the choices are gone.
        chosen_horses = sorted(
            int(str(name).removeprefix("no"))
            for name in page.locator(f"{_RUNNERS}:checked").evaluate_all(
                "boxes => boxes.map(box => box.id)"
            )
        )
        if chosen_horses != list(horses):
            raise SiteUnavailable("the runners were loaded again while a bet was entered")
        if _normalize(page.locator(".selection-match strong").inner_text()) != "1":
            raise SiteMismatch("the selection is not exactly one combination")
        page.locator("button[ng-click='vm.onSet()']").click()
        # The form is empty again once the site has taken the bet.
        page.locator(f"#no{horses[0]}:not(:checked)").wait_for(state="attached")
        self._require_known_screen()

    def _wait_for_runners(self) -> None:
        self._page.locator(_RUNNERS).first.wait_for(state="attached")
        self._page.locator(".ipat-vote-table .loading-inner").wait_for(state="hidden")

    def _open_list(self) -> None:
        box = self._page.locator(_LIST)
        if box.count() == 0:
            self._page.locator("button.btn-vote-list:visible").click()
            box.wait_for()
        box.locator("td.total .number").wait_for()

    def _close_list(self) -> None:
        box = self._page.locator(_LIST)
        box.get_by_role("button", name="閉じる", exact=True).click()
        box.wait_for(state="hidden")
        self._require_known_screen()

    def _read_settled_list(self) -> PurchaseList:
        end = clock.monotonic() + _STEP_SECONDS
        earlier: PurchaseList | None = None
        # The site fills the list after it has opened. What looks wrong for a moment may be
        # half drawn, so trust only what two readings in a row agree on.
        while True:
            problem = SiteMismatch("the purchase list keeps changing")
            try:
                shown = self._read_open_list()
            except SiteMismatch as exc:
                shown, problem = None, exc
            if shown is not None and shown == earlier:
                return shown
            if clock.monotonic() > end:
                raise problem
            earlier = shown
            self._page.wait_for_timeout(_POLL_SECONDS * 1000)

    def _read_open_list(self) -> PurchaseList:
        box = self._page.locator(_LIST)
        lines = box.locator("tr:has(td.vote-content)")
        count = lines.count()
        if count == 0 and _EMPTY_TEXT not in _normalize(box.inner_text()):
            raise SiteMismatch("the purchase list shows neither bets nor that it is empty")
        bets = tuple(self._read_line(lines.nth(index)) for index in range(count))
        return PurchaseList(bets, _yen(box.locator("td.total .number").inner_text()))

    def _read_line(self, line: Locator) -> ListedBet:
        if line.locator("td.situation img[src*='icon-betresult']").count():
            raise SiteMismatch("a line of the purchase list is closed or scratched")
        match = _LINE.fullmatch(_normalize(line.locator("td.vote-content").inner_text()))
        venues = {name: code for code, name in _VENUES.items()}
        if match is None or match["venue"] not in venues or match["weekday"] not in _WEEKDAYS:
            raise SiteMismatch("a line of the purchase list cannot be read")
        types = {name: bet_type for bet_type, name in _BET_TYPES.items()}
        horses = [
            _normalize(text)
            for text in line.locator(".horse-combi-list .set-heading:visible").all_inner_texts()
        ]
        amount = _normalize(line.locator("td.amount input").input_value())
        if not amount.isdigit():
            raise SiteMismatch("an amount of the purchase list cannot be read")
        return ListedBet(
            venue=venues[match["venue"]],
            weekday=_WEEKDAYS.index(match["weekday"]),
            race_number=int(match["race"]),
            bet_type=types[match["type"]],
            selection="-".join(horses),
            stake_yen=int(amount) * 100,
            closes_at=time.fromisoformat(match["close"].zfill(5)),
        )

    def _read_receipt(self) -> Receipt:
        end = clock.monotonic() + _STEP_SECONDS
        earlier: Receipt | None = None
        # As with the list, trust only a receipt that is drawn completely and has stayed so.
        # The deposit can follow later; a receipt with another fall is returned at the end.
        while clock.monotonic() <= end:
            shown = None
            with suppress(SiteMismatch):
                shown = self._read_open_receipt()
            if shown is not None and shown == earlier and shown.deposit_fits:
                return shown
            earlier = shown
            self._page.wait_for_timeout(_POLL_SECONDS * 1000)
        if earlier is None:
            raise SiteUnavailable("the receipt was not complete")
        # Either the deposit differs, or there was no time to read a fitting receipt twice.
        return replace(earlier, deposit_fits=False)

    def _read_open_receipt(self) -> Receipt | None:
        """Return the receipt, or None while it does not have a line for every bet."""
        box = self._page.locator(_LIST)
        text = _normalize(box.inner_text())
        # The receipt number is on this screen too; it is neither kept nor returned.
        count = re.search(r"受付組数:([\d,]+)", text)
        total = re.search(r"購入金額:([\d,]+)円", text)
        lines = box.locator("tr:has(td.vote-content)")
        if count is None or total is None or lines.count() != _yen(count[1]):
            return None
        return Receipt(
            bet_count=_yen(count[1]),
            total_yen=_yen(total[1]),
            all_valid=lines.locator("td.situation img").count() == 0,
            deposit_fits=self._deposit - self._read_deposit() == self._total,
        )

    def _read_deposit(self) -> int:
        return _yen(self._page.locator(_LIST).locator(".amount-limit").inner_text().rstrip("円"))

    def _total_field(self) -> Locator:
        return self._page.locator(_LIST).locator(_TOTAL_INPUT)

    def _purchase_button(self) -> Locator:
        return self._page.locator(_LIST).get_by_role("button", name="購入する", exact=True)

    def _act(self, action: Literal["look", "press", "withdraw"], latest: float = 0.0) -> bool:
        """Act on the known question if it is open and unanswered; return whether it was.

        ``look`` and ``press`` also need its button on top; ``press`` must reach the page
        before ``latest``, in seconds since the epoch.
        """
        arguments = [_QUESTION, action, latest * 1000]
        state = self._page.locator(_DIALOG).evaluate_all(_ANSWER, arguments)
        return str(state) == "ready"

    def _stays_answerable(self) -> bool:
        self._page.wait_for_timeout(_POLL_SECONDS * 1000)
        return self._act("look")

    def _read_foreign_message(self) -> str:
        """Return the text of a message other than the question, or nothing.

        A closing message can lose its text before it disappears, so only the text counts.
        """
        bodies = self._page.locator(_DIALOG).locator(_DIALOG_TEXT).all_inner_texts()
        texts = [text for text in map(_normalize, bodies) if text and text != _QUESTION]
        return texts[0] if texts else ""

    def _require_question(self) -> None:
        dialog = self._page.locator(_DIALOG)
        if self._native_dialog or dialog.count() != 1:
            raise SiteMismatch("another message than the known question appeared")
        if _normalize(dialog.locator(_DIALOG_TEXT).inner_text()) != _QUESTION:
            raise SiteMismatch("the question of the site is not the known one")

    def _answer_dialog(self, expected: str) -> None:
        dialog = self._page.locator(_DIALOG)
        dialog.first.wait_for()
        if dialog.count() != 1 or expected not in _normalize(dialog.inner_text()):
            raise SiteMismatch("an unknown message appeared")
        # The button is looked up by the text again, in case the message has changed since.
        dialog.filter(has_text=expected).locator("button.btn-ok").click()
        dialog.wait_for(state="hidden")

    def _require_form(self) -> None:
        for element in (self._total_field(), self._purchase_button()):
            if element.count() != 1 or element.is_disabled():
                raise SiteMismatch("the total field or the purchase button cannot be used")

    def _require_known_screen(self) -> None:
        if self._page.locator(_DIALOG).count():
            raise SiteMismatch("an unknown message appeared")
        self._require_same_page()

    def _require_same_page(self) -> None:
        if self._native_dialog:
            raise SiteMismatch("an unknown message appeared")
        if self._left_known_page():
            raise SiteMismatch("the site opened another page")

    def _left_known_page(self) -> bool:
        """Return whether a native message, a second page or another host has appeared."""
        return (
            self._native_dialog
            or len(self._page.context.pages) != 1
            or urlsplit(self._page.url).netloc != self._host
        )

    def _refuse_native_dialog(self, dialog: object) -> None:
        from playwright.sync_api import Dialog

        self._native_dialog = True
        cast(Dialog, dialog).dismiss()


def _normalize(text: str) -> str:
    """Return the text in half-width form without any white space."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _yen(text: str) -> int:
    digits = _normalize(text).replace(",", "")
    if not digits.isdigit():
        raise SiteMismatch("an amount on the site cannot be read")
    return int(digits)
