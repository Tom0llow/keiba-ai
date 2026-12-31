"""Define what the purchase workflow needs from a voting site."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from typing import Protocol

from models.betting.purchase_ledger import LedgerBetType
from purchasing.order import PurchaseOrder


class SiteError(RuntimeError):
    """The site could not be used; neither text contains a value shown or typed there.

    Attributes:
        reason: Short code for the record of a sent race.
    """

    reason = "site_error"

    def __init__(self, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        if reason is not None:
            self.reason = reason


class SiteUnavailable(SiteError):
    """The site did not answer in time; before sending, trying once more is safe."""

    reason = "no_answer"


class SiteMismatch(SiteError):
    """The site shows something else than expected; trying again would not help."""

    reason = "unknown_screen"


class ButtonNotPressed(SiteError):
    """The system did not press the purchase button, so the site was not asked to sell."""

    reason = "button_not_pressed"


class QuestionChanged(SiteError):
    """The system did not press OK, because the question could not be answered any more.

    Whether nobody else answered it is open until ``VotingSite.withdraw`` succeeds.
    """

    reason = "question_changed"


@dataclass(frozen=True)
class ListedBet:
    """One line of the site's purchase list.

    Attributes:
        venue: Two-digit JRA racecourse code.
        weekday: Weekday of the race, Monday is 0.
        race_number: Race number of the day.
        bet_type: Bet type of the line.
        selection: Horse numbers in the form of the purchase ledger.
        stake_yen: Entered amount.
        closes_at: Sales close (JST) shown for the race.
    """

    venue: str
    weekday: int
    race_number: int
    bet_type: LedgerBetType
    selection: str
    stake_yen: int
    closes_at: time


@dataclass(frozen=True)
class PurchaseList:
    """The site's purchase list and the total it shows."""

    bets: tuple[ListedBet, ...]
    total_yen: int


@dataclass(frozen=True)
class Receipt:
    """What the site shows after it has taken a list.

    Attributes:
        bet_count: Number of bets on the receipt.
        total_yen: Amount on the receipt.
        all_valid: Whether no line carries a mark such as closed or scratched.
        deposit_fits: Whether the deposit fell by exactly the amount of the order. Chrome can
            repeat a request by itself, and then the site may have sold twice.
    """

    bet_count: int
    total_yen: int
    all_valid: bool
    deposit_fits: bool


class VotingSite(Protocol):
    """One signed-in session of the voting site."""

    def read_list(self) -> PurchaseList:
        """Return the current purchase list."""

    def enter(self, order: PurchaseOrder) -> None:
        """Put every bet of the order on the purchase list."""

    def clear_list(self) -> None:
        """Delete every line of the purchase list."""

    def check_form(self, total_yen: int) -> bool:
        """Check that the total field and the purchase button can be used.

        Returns:
            Whether the deposit covers the total.
        """

    def prepare(self, total_yen: int) -> PurchaseList:
        """Open the list, type the total and return the list as it is then shown.

        The list stays open. Typing the total sends nothing.
        """

    def ask_to_send(self, within_seconds: float) -> None:
        """Press the purchase button once and wait until the known question can be answered.

        ``ButtonNotPressed`` means that the button could not be used within ``within_seconds``
        and was not pressed.

        An error leaves open whether anything was sent: a site that differs from the practice
        site could sell without asking.
        """

    def withdraw(self) -> None:
        """Take the question away while it is still unanswered, then close the window.

        Only when this succeeds is it certain that nothing was bought.
        """

    def abandon(self) -> None:
        """Close the window, whatever it shows."""

    def send(self, within_seconds: float) -> Receipt:
        """Answer the question with OK, once and without any wait, and read the receipt.

        OK is not pressed when the page gets to it only after ``within_seconds``.

        ``QuestionChanged`` means that the system did not press OK. Any other error leaves open whether anything was bought.
        """
