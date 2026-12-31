"""Register credentials, buy one order and settle unknown outcomes (ADR-065)."""

from __future__ import annotations

import getpass
import json
import logging
import os
import sys
import traceback
from contextlib import suppress
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, NoReturn

import typer

if TYPE_CHECKING:
    from configuration.purchase import PurchaseConfig
    from purchasing.journal import PurchaseJournal
    from purchasing.workflow import PurchaseReport

_ATTEMPTS = 3
_PROMPTS = {
    "inet_id": "INET-ID (8 letters and digits)",
    "member_number": "加入者番号 / member number (8 digits)",
    "pin": "暗証番号 / PIN (4 digits)",
    "p_ars_number": "P-ARS番号 / P-ARS number (4 digits)",
}

# The race was sent, or may have been, and a person has to act.
_EXIT_UNSETTLED = 3
_UNSETTLED_TEXT = (
    "race {race} may have been bought. Do not buy it again. Check the voting history (投票履歴) "
    "on the site, then run purchase resolve. No other race is bought until then."
)
_NOTICE_TEXT = (
    "JRA showed a notice after signing in; it was closed unread. Sign in by hand to read it."
)
_UNRECORDED_TEXT = (
    "race {race} was bought but is not in the ledger; run purchase resolve --outcome accepted, "
    "then purchase resume"
)

PurchaseConfigOption = Annotated[
    Path,
    typer.Option("--purchase-config", help="Path to the purchase TOML configuration."),
]
RaceOption = Annotated[str, typer.Option("--race", help="Race ID of 16 digits.")]
LedgerOption = Annotated[Path, typer.Option("--ledger", help="Purchase ledger (JSON Lines).")]


class RunMode(StrEnum):
    """How far ``purchase run`` goes."""

    DRY_RUN = "dry-run"
    AUTO = "auto"


class ResolvedOutcome(StrEnum):
    """What a person found in the voting history of the site."""

    ACCEPTED = "accepted"
    NOT_ACCEPTED = "not-accepted"


def purchase_register_credentials(
    purchase_config: PurchaseConfigOption = Path("configs/purchase.toml"),
) -> None:
    """Ask for the four Soku-PAT numbers without showing them and store them encrypted.

    Each number is typed twice. They are accepted only from the keyboard of a terminal, never
    from an argument, an environment variable or a pipe. An earlier registration is replaced.
    """
    from configuration.purchase import PurchaseConfig
    from purchasing.credentials import IpatCredentials, save_credentials
    from purchasing.windows_secret import protect, restrict_to_current_user

    command = "purchase register-credentials"
    try:
        config = PurchaseConfig.from_toml(purchase_config)
        _refuse_agents(config)
        if not _is_terminal():
            raise ValueError("run it yourself in a PowerShell window; hidden input needs one")
        typer.echo("Nothing appears while you type. Type each number twice.")
        credentials = IpatCredentials(**{name: _ask_twice(name) for name in _PROMPTS})
        save_credentials(
            config.credentials_file, credentials, protect=protect, restrict=restrict_to_current_user
        )
    except KeyboardInterrupt as exc:
        typer.echo(f"{command} failed: interrupted; nothing was stored", err=True)
        raise typer.Exit(code=130) from exc
    except (ValueError, OSError) as exc:
        typer.echo(f"{command} failed: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo("ok: the credentials are stored encrypted; run purchase check-credentials")


def purchase_check_credentials(
    purchase_config: PurchaseConfigOption = Path("configs/purchase.toml"),
) -> None:
    """Check that the stored numbers can be decrypted and have the right form.

    It does not connect to the voting site, so it cannot tell whether the numbers are correct.
    """
    from configuration.purchase import PurchaseConfig
    from purchasing.credentials import load_credentials
    from purchasing.windows_secret import unprotect

    try:
        config = PurchaseConfig.from_toml(purchase_config)
        _refuse_agents(config)
        load_credentials(config.credentials_file, unprotect=unprotect)
    except (ValueError, OSError) as exc:
        typer.echo(f"purchase check-credentials failed: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo("ok: four numbers in the right form are stored (not checked with JRA)")


def purchase_run(
    race: RaceOption,
    sales_close: Annotated[
        str, typer.Option("--sales-close", help="Sales close of the race as HH:MM (JST).")
    ],
    ledger: LedgerOption,
    mode: Annotated[
        RunMode,
        typer.Option(
            "--mode",
            help="dry-run enters, compares and deletes the bets; auto buys them without asking "
            "you again.",
        ),
    ],
    bets: Annotated[
        list[str],
        typer.Option("--bet", help="A bet as <bet_type>:<selection>:<stake_yen>; repeatable."),
    ],
    show_window: Annotated[
        bool, typer.Option("--show-window", help="Show the browser; do not click in it.")
    ] = False,
    purchase_config: PurchaseConfigOption = Path("configs/purchase.toml"),
) -> None:
    """Enter the given bets of one race on the voting site and, with auto, buy them.

    Exit code 0 means a finished dry run or a purchase that is in the ledger. With 1 nothing
    was bought. With 3 the race may have been bought and needs you: follow the instruction.
    """
    from configuration.purchase import PurchaseConfig
    from data.storage.file_lock import FileLock, lock_beside
    from models.betting.policy import BettingPolicy
    from purchasing.credentials import load_credentials
    from purchasing.guard import Limits
    from purchasing.ipat_site import IpatSiteSettings, open_ipat_site
    from purchasing.journal import PurchaseJournal
    from purchasing.ledger_file import read_ledger, record_bets
    from purchasing.order import parse_order
    from purchasing.windows_secret import unprotect
    from purchasing.workflow import PurchaseWorkflow

    command = "purchase run"
    journal: PurchaseJournal | None = None
    sent_before = False
    notices: list[str] = []

    def tell_notice() -> None:
        if not notices:
            notices.append(_NOTICE_TEXT)
            with suppress(OSError):
                typer.echo(_NOTICE_TEXT, err=True)

    try:
        config = PurchaseConfig.from_toml(purchase_config)
        _refuse_agents(config)
        order = parse_order(race, sales_close, bets)
        # Checked before the lock file is created beside it.
        read_ledger(ledger)
        journal = PurchaseJournal(config.state_dir)
        sent_before = journal.was_sent(race)
        policy = BettingPolicy()
        settings = IpatSiteSettings(
            url=config.site_url,
            headless=not show_window,
        )
        workflow = PurchaseWorkflow(
            journal=journal,
            read_ledger=lambda: read_ledger(ledger),
            record=lambda bought, now: record_bets(ledger, bought, now),
            open_site=lambda: open_ipat_site(
                settings,
                load_credentials(config.credentials_file, unprotect=unprotect),
                tell_notice,
            ),
            limits=Limits(
                race_yen=policy.race_budget_yen,
                day_yen=config.daily_limit_yen,
                year_yen=policy.annual_budget_yen,
            ),
            send_lead=timedelta(seconds=config.send_lead_seconds),
            clock=_clock,
        )
        for bet in order.bets:
            typer.echo(
                f"{mode} {race} {bet.bet_type} {bet.selection} {bet.stake_yen} yen", err=True
            )
        with FileLock(journal.lock_path), lock_beside(ledger):
            report = workflow.run(order, "dry-run" if mode is RunMode.DRY_RUN else "auto")
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, KeyboardInterrupt):
            # Playwright's connection ends with the interrupt, and asyncio would print that as
            # an exception below the instruction that the person has to read.
            logging.getLogger("asyncio").setLevel(logging.CRITICAL)
        if journal is not None and not sent_before:
            _exit_interrupted(command, journal, race, ledger, exc)
        _exit_failed(command, exc)
    code, text = _judge_report(command, race, report)
    summary = {
        "bets": len(order.bets),
        "mode": mode.value,
        "notice_shown": bool(notices),
        "outcome": report.outcome,
        "race_id": order.race_id,
        "reason": report.reason,
        "recorded": report.recorded,
        "seconds": report.seconds,
        "total_yen": order.total_yen,
    }
    # The exit code must be right even when the output cannot be written.
    with suppress(OSError, KeyboardInterrupt):
        typer.echo(json.dumps(summary, sort_keys=True))
        if text is not None:
            typer.echo(text, err=True)
    raise typer.Exit(code=code)


def _judge_report(command: str, race: str, report: PurchaseReport) -> tuple[int, str | None]:
    if report.outcome == "unknown":
        return _EXIT_UNSETTLED, _UNSETTLED_TEXT.format(race=race)
    if report.outcome == "not_accepted":
        return 1, f"{command}: stopped before the last button ({report.reason}); nothing was bought"
    if report.outcome == "accepted" and not report.recorded:
        return _EXIT_UNSETTLED, _UNRECORDED_TEXT.format(race=race)
    if report.reason is not None:
        return 0, f"{command}: the dry run is complete, but the deposit does not cover the order"
    return 0, None


def _exit_interrupted(
    command: str, journal: PurchaseJournal, race: str, ledger: Path, exc: BaseException
) -> None:
    """Exit by what is on record when the run ended after the race had been sent."""
    from purchasing.guard import missing_bets
    from purchasing.ledger_file import read_ledger

    outcome = journal.outcome(race)
    if outcome is None:
        return
    code, text = _EXIT_UNSETTLED, _UNSETTLED_TEXT
    if outcome == "not_accepted":
        code, text = 1, "race {race} was not bought"
    elif outcome == "accepted":
        text = _UNRECORDED_TEXT
        with suppress(ValueError, OSError, RuntimeError):
            sent = {item.race_id: item for item in journal.sent_races()}[race]
            if not missing_bets(sent, read_ledger(ledger)):
                code, text = 0, "race {race} was bought and is in the ledger"
    with suppress(OSError, KeyboardInterrupt):
        typer.echo(f"{command}: {_describe(exc)}", err=True)
        typer.echo(text.format(race=race), err=True)
    raise typer.Exit(code=code) from None


def purchase_resolve(
    race: RaceOption,
    outcome: Annotated[
        ResolvedOutcome,
        typer.Option("--outcome", help="What the voting history of the site shows."),
    ],
    ledger: LedgerOption,
    purchase_config: PurchaseConfigOption = Path("configs/purchase.toml"),
) -> None:
    """Settle a race, or correct your own answer, after checking the site's voting history.

    accepted: every bet was accepted; the bets are added to the ledger unless they are there.
    not-accepted: the ledger is not changed. If only some bets were accepted, first record
    those with model record-purchases.
    """
    from configuration.purchase import PurchaseConfig
    from data.storage.file_lock import FileLock, lock_beside
    from purchasing.guard import missing_bets
    from purchasing.journal import JournalError, PurchaseJournal
    from purchasing.ledger_file import complete_ledger, read_ledger

    command = "purchase resolve"
    try:
        config = PurchaseConfig.from_toml(purchase_config)
        _refuse_agents(config)
        journal = PurchaseJournal(config.state_dir)
        read_ledger(ledger)
        with FileLock(journal.lock_path), lock_beside(ledger):
            now = _clock()
            earlier = journal.outcome(race)
            added = left = False
            if outcome is ResolvedOutcome.ACCEPTED:
                # An accepted race can still lack its ledger entry; nothing else is open then.
                if journal.outcome(race) != "accepted":
                    journal.check_open(race)
                sent = {item.race_id: item for item in journal.sent_races()}[race]
                if not sent.bets:
                    raise JournalError(f"the record of race {race} cannot be read")
                # The ledger comes first: without the result the race stays unresolved.
                added = complete_ledger(ledger, sent, now)
                if sent.outcome != "accepted":
                    journal.finish(race, "accepted", now, by_person=True)
            else:
                # This also settles a record that a power cut left unreadable.
                journal.finish(race, "not_accepted", now, by_person=True)
                sent = {item.race_id: item for item in journal.sent_races()}[race]
                # Bets that were bought by hand since then must stay in the ledger. An unreadable
                # record names no bets; the person has just recorded what was really bought.
                left = (
                    earlier == "accepted"
                    and bool(sent.bets)
                    and not missing_bets(sent, read_ledger(ledger))
                )
    except (ValueError, OSError, RuntimeError) as exc:
        _exit_failed(command, exc)
    typer.echo(f"ok: race {race} is settled; {'bets added to' if added else 'no change of'} ledger")
    if left:
        typer.echo("the ledger still has these bets; delete their lines by hand", err=True)


def purchase_enable(
    purchase_config: PurchaseConfigOption = Path("configs/purchase.toml"),
) -> None:
    """Allow purchases without a further question on this PC; a dry run does not need it."""
    _switch("purchase enable", purchase_config, "enable", "purchases are enabled on this PC")


def purchase_disable(
    purchase_config: PurchaseConfigOption = Path("configs/purchase.toml"),
) -> None:
    """Turn purchases off, as they are at the beginning."""
    _switch("purchase disable", purchase_config, "disable", "purchases are disabled")


def purchase_stop(
    purchase_config: PurchaseConfigOption = Path("configs/purchase.toml"),
) -> None:
    """Stop purchases at once; a running one stops too, unless it has pressed OK already."""
    _switch("purchase stop", purchase_config, "stop", "purchases are stopped")


def purchase_resume(
    purchase_config: PurchaseConfigOption = Path("configs/purchase.toml"),
) -> None:
    """Remove the stop mark; races with an unknown outcome still have to be resolved."""
    _switch("purchase resume", purchase_config, "resume", "the stop mark is removed")


def _switch(command: str, purchase_config: Path, change: str, message: str) -> None:
    from configuration.purchase import PurchaseConfig
    from purchasing.journal import PurchaseJournal

    try:
        config = PurchaseConfig.from_toml(purchase_config)
        if change in {"enable", "resume"}:
            _refuse_agents(config)
        journal = PurchaseJournal(config.state_dir)
        # No lock: stopping must work while a purchase runs.
        {
            "enable": journal.enable,
            "disable": journal.disable,
            "stop": lambda: journal.stop("stopped by a person; run purchase resume to go on"),
            "resume": journal.resume,
        }[change]()
    except (ValueError, OSError) as exc:
        _exit_failed(command, exc)
    typer.echo(f"ok: {message}")


def _refuse_agents(config: PurchaseConfig) -> None:
    """Refuse a Claude Code terminal, where an agent could spend money or read the numbers.

    This prevents a mistake, not intent: the variable can be removed. Editors set it in their
    own terminals too, so a person uses a separate PowerShell window.
    """
    if config.is_real_site and os.environ.get("CLAUDECODE"):
        raise ValueError(
            "this terminal belongs to Claude Code; run it yourself in your own PowerShell window"
        )


def _exit_failed(command: str, exc: BaseException) -> NoReturn:
    typer.echo(f"{command} failed: {_describe(exc)}", err=True)
    raise typer.Exit(code=130 if isinstance(exc, KeyboardInterrupt) else 1) from None


def _describe(exc: BaseException) -> str:
    if isinstance(exc, KeyboardInterrupt):
        return "interrupted"
    # The purchasing package and the standard errors below never repeat a credential.
    if isinstance(exc, (ValueError, OSError)) or type(exc).__module__.startswith(
        ("purchasing.", "data.")
    ):
        return " ".join(str(exc).split())
    # The text of an unforeseen error is unknown, so only its kind and place are shown.
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return f"unexpected {type(exc).__name__} at {Path(frame.filename).name}:{frame.lineno}"


def _clock() -> datetime:
    from models.betting.purchase_ledger import JST

    return datetime.now(JST)


def _ask_twice(name: str) -> str:
    from purchasing.credentials import CredentialsError, check_credential

    for _ in range(_ATTEMPTS):
        value = _ask(f"{_PROMPTS[name]}: ").strip()
        try:
            check_credential(name, value)
        except CredentialsError as exc:
            typer.echo(f"{exc}; try again", err=True)
            continue
        if _ask("  the same again: ").strip() == value:
            return value
        typer.echo("the two entries differ; try again", err=True)
    raise CredentialsError(f"{name} was not entered correctly {_ATTEMPTS} times")


def _ask(prompt: str) -> str:
    return getpass.getpass(prompt)


def _is_terminal() -> bool:
    # getpass shows the input when the standard input is replaced or redirected.
    return sys.stdin is sys.__stdin__ and sys.stdin is not None and sys.stdin.isatty()
