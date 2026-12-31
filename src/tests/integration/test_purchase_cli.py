"""Tests for the ``purchase`` commands, with made-up numbers only."""

import logging
import os
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from datetime import timedelta
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner, Result

from cli import purchasing as cli_purchasing
from configuration.purchase import PurchaseConfig
from data.storage.file_lock import FileLock, lock_beside
from main import app
from models.betting.purchase_ledger import parse_ledger
from purchasing import ipat_site, windows_secret
from purchasing.journal import Outcome, PurchaseJournal
from purchasing.order import parse_order
from purchasing.site import SiteMismatch
from purchasing.workflow import PurchaseReport
from tests.purchase_fixtures import BETS, NOW, RACE_ID, ledger_bytes
from tests.reference_fixtures import ROOT

pytestmark = pytest.mark.integration

REAL_SITE = "https://www.ipat.jra.go.jp/"
ANSWERS = ("ZX81QW90", "73519264", "8642", "9753")
SETTINGS = """[purchase]
credentials_file = "secret/credentials"
state_dir = "state"
site_url = "http://127.0.0.1:1/"
send_lead_seconds = 20
daily_limit_yen = 1000
"""


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def flip(data: bytes) -> bytes:
        return bytes(value ^ 0x5A for value in data)

    monkeypatch.setattr(windows_secret, "protect", flip)
    monkeypatch.setattr(windows_secret, "unprotect", flip)
    monkeypatch.setattr(windows_secret, "restrict_to_current_user", lambda _: None)
    path = tmp_path / "purchase.toml"
    path.write_text(SETTINGS, encoding="utf-8")
    return path


def _invoke(command: str, config: Path) -> Result:
    return CliRunner().invoke(app, ["purchase", command, "--purchase-config", str(config)])


def _type(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> Iterator[str]:
    remaining = iter(answers)
    monkeypatch.setattr(cli_purchasing, "_is_terminal", lambda: True)
    monkeypatch.setattr(cli_purchasing, "_ask", lambda _: next(remaining))
    return remaining


def _assert_hidden(text: str, answers: tuple[str, ...] = ANSWERS) -> None:
    assert not [value for value in answers if value in text]


def test_register_then_check(config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    restricted: list[Path] = []
    monkeypatch.setattr(windows_secret, "restrict_to_current_user", restricted.append)
    remaining = _type(monkeypatch, [value for value in ANSWERS for _ in range(2)])

    registered = _invoke("register-credentials", config)
    checked = _invoke("check-credentials", config)

    assert registered.exit_code == 0, registered.output
    assert checked.exit_code == 0, checked.output
    assert checked.output.startswith("ok: ")
    assert next(remaining, None) is None
    assert [path.parent.name for path in restricted] == ["secret"]
    _assert_hidden(registered.output + checked.output)


def test_a_typing_error_is_asked_again(config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    others = [value for value in ANSWERS[1:] for _ in range(2)]
    _type(monkeypatch, ["ZX81", "ZX81QW90", "ZX81QW99", " ZX81QW90 ", "ZX81QW90", *others])

    result = _invoke("register-credentials", config)

    assert result.exit_code == 0, result.output
    assert "inet_id must be 8" in result.output
    assert "the two entries differ" in result.output
    _assert_hidden(result.output, (*ANSWERS, "ZX81"))


def test_three_typing_errors_store_nothing(config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _type(monkeypatch, ["bad-value"] * 3)

    result = _invoke("register-credentials", config)

    assert result.exit_code == 1
    assert "bad-value" not in result.output
    assert not (config.parent / "secret").exists()


def test_an_interrupt_stores_nothing(config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(_: str) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_purchasing, "_is_terminal", lambda: True)
    monkeypatch.setattr(cli_purchasing, "_ask", interrupt)

    result = _invoke("register-credentials", config)

    assert result.exit_code == 130
    assert not (config.parent / "secret").exists()


def test_piped_numbers_are_refused(config: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "src" / "main.py"),
            "purchase",
            "register-credentials",
            "--purchase-config",
            str(config),
        ],
        input="\n".join(value for value in ANSWERS for _ in range(2)),
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )

    assert result.returncode == 1
    assert "PowerShell window" in result.stderr
    _assert_hidden(result.stdout + result.stderr)
    assert not (config.parent / "secret").exists()


def test_check_without_a_registration_fails(config: Path) -> None:
    result = _invoke("check-credentials", config)

    assert result.exit_code == 1
    assert "no credentials are registered" in result.output


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (SETTINGS, "", "[purchase] section"),
        ('state_dir = "state"\n', "", "missing [purchase] settings: state_dir"),
        ('state_dir = "state"\n', 'state_dir = "state"\npin = "8642"\n', "settings: pin"),
        ("http://127.0.0.1:1/", f"{REAL_SITE[:-1]}.example.com/", "site_url must be on"),
        ("http://127.0.0.1:1/", REAL_SITE.replace("https", "http"), "site_url must be on"),
        # Another directory would not know what this PC has already sent.
        ("http://127.0.0.1:1/", REAL_SITE, "state_dir must be ~/.keiba-ai/purchase"),
        # A test site must not receive the real numbers or share the real record.
        ('"secret/credentials"', '"~/.keiba-ai/ipat-credentials"', "must not use"),
        ('state_dir = "state"', 'state_dir = "~/.keiba-ai/purchase"', "must not use"),
        ("= 20", "= 9", "send_lead_seconds"),
        ("= 1000", "= 10100", "daily_limit_yen"),
        ("= 1000", "= true", "daily_limit_yen"),
    ],
)
def test_wrong_settings_are_refused(config: Path, old: str, new: str, message: str) -> None:
    config.write_text(SETTINGS.replace(old, new), encoding="utf-8")

    result = _invoke("check-credentials", config)

    assert result.exit_code == 1
    assert message in result.output
    assert "8642" not in result.output


def test_the_tracked_settings_are_valid_and_keep_everything_outside_the_repository() -> None:
    settings = PurchaseConfig.from_toml(ROOT / "configs" / "purchase.toml")

    assert settings.site_url == REAL_SITE
    assert settings.is_real_site
    assert settings.daily_limit_yen == 1_000
    for path in (settings.credentials_file, settings.state_dir):
        assert not path.is_relative_to(ROOT)


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def refuse(*_: object) -> None:
        raise AssertionError("the site must not be opened")

    monkeypatch.setattr(ipat_site, "open_ipat_site", refuse)
    monkeypatch.setattr(cli_purchasing, "_clock", lambda: NOW)
    path = tmp_path / "ledger.jsonl"
    path.write_bytes(ledger_bytes())
    return path


def _run(config: Path, ledger: Path, *bets: str, mode: str = "auto") -> Result:
    return CliRunner().invoke(app, _arguments(config, ledger, bets or BETS, mode))


def _arguments(config: Path, ledger: Path, bets: Sequence[str], mode: str) -> list[str]:
    options = ["--race", RACE_ID, "--sales-close", "16:08", "--mode", mode]
    given = [part for bet in bets for part in ("--bet", bet)]
    files = ["--ledger", str(ledger), "--purchase-config", str(config)]
    return ["purchase", "run", *options, *files, *given]


def _resolve_arguments(config: Path, ledger: Path, outcome: str) -> list[str]:
    options = ["--race", RACE_ID, "--outcome", outcome, "--ledger", str(ledger)]
    return ["purchase", "resolve", *options, "--purchase-config", str(config)]


def _resolve(config: Path, ledger: Path, outcome: str) -> Result:
    return CliRunner().invoke(app, _resolve_arguments(config, ledger, outcome))


def _send(config: Path, outcome: Outcome | None) -> PurchaseJournal:
    journal = PurchaseJournal(config.parent / "state")
    journal.begin_sending(parse_order(RACE_ID, "16:08", BETS), NOW)
    if outcome is not None:
        journal.finish(RACE_ID, outcome, NOW, by_person=False)
    return journal


def test_purchases_are_off_until_enabled_and_can_be_stopped(config: Path, ledger: Path) -> None:
    seen = [_run(config, ledger)]
    for command in ("enable", "stop"):
        assert _invoke(command, config).exit_code == 0
        seen.append(_run(config, ledger, "win:03:1100"))
    for command in ("resume", "disable"):
        assert _invoke(command, config).exit_code == 0
    seen.append(_run(config, ledger))

    reasons = ("disabled:", "day_limit:", "stopped:", "disabled:")
    for reason, result in zip(reasons, seen, strict=True):
        assert reason in result.output
        assert result.exit_code == 1


@pytest.mark.parametrize("command", ["stop", "disable"])
def test_stopping_works_while_a_purchase_runs(config: Path, ledger: Path, command: str) -> None:
    _invoke("enable", config)
    journal = PurchaseJournal(config.parent / "state")
    with FileLock(journal.lock_path), lock_beside(ledger):
        result = _invoke(command, config)

    assert result.exit_code == 0, result.output
    assert journal.stop_reason is not None or not journal.enabled


def test_two_purchases_exclude_each_other_whatever_their_ledgers(
    config: Path, ledger: Path
) -> None:
    _invoke("enable", config)
    with FileLock(PurchaseJournal(config.parent / "state").lock_path):
        result = _run(config, ledger)

    assert result.exit_code == 1
    assert "purchase.lock is held by another process" in " ".join(result.output.split())


@pytest.mark.parametrize("mode", ["dry-run", "auto"])
@pytest.mark.parametrize("shown", [False, True])
def test_the_window_is_shown_only_on_request(
    config: Path, ledger: Path, monkeypatch: pytest.MonkeyPatch, mode: str, shown: bool
) -> None:
    seen: list[ipat_site.IpatSiteSettings] = []

    def open_site(settings: ipat_site.IpatSiteSettings, *_: object) -> None:
        seen.append(settings)
        raise SiteMismatch("enough for this test")

    _invoke("enable", config)
    monkeypatch.setattr(ipat_site, "open_ipat_site", open_site)
    monkeypatch.setattr("purchasing.credentials.load_credentials", lambda *_, **__: None)
    options = _arguments(config, ledger, BETS, mode) + (["--show-window"] if shown else [])

    assert CliRunner().invoke(app, options).exit_code == 1
    assert [settings.headless for settings in seen] == [not shown]


def test_the_order_is_printed_before_the_site_opens(config: Path, ledger: Path) -> None:
    result = _run(config, ledger, "win:03:100", "trio:01-03-07:300")

    # Purchases are still disabled, so the site was never reached.
    assert "disabled:" in result.output
    assert f"auto {RACE_ID} win 03 100 yen" in result.output
    assert f"auto {RACE_ID} trio 01-03-07 300 yen" in result.output


@pytest.fixture
def reached(config: Path, ledger: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Let runs end at the site and note whether they came that far."""
    seen: list[str] = []

    def open_site(*_: object) -> None:
        seen.append("site")
        raise SiteMismatch("enough for this test")

    _invoke("enable", config)
    monkeypatch.setattr(ipat_site, "open_ipat_site", open_site)
    monkeypatch.setattr("purchasing.credentials.load_credentials", lambda *_, **__: None)
    return seen


@pytest.mark.parametrize(("seconds", "allowed"), [(-1, True), (0, False)])
def test_the_configured_lead_decides_the_deadline(
    config: Path,
    ledger: Path,
    reached: list[str],
    monkeypatch: pytest.MonkeyPatch,
    seconds: int,
    allowed: bool,
) -> None:
    config.write_text(SETTINGS.replace("= 20", "= 45"), encoding="utf-8")
    deadline = NOW.replace(hour=16, minute=7, second=15)
    monkeypatch.setattr(cli_purchasing, "_clock", lambda: deadline + timedelta(seconds=seconds))

    result = _run(config, ledger)

    assert bool(reached) == allowed
    assert ("too_late" in result.output) != allowed


@pytest.mark.parametrize(
    ("spent", "daily_limit", "reason"),
    [
        # The order adds 700 yen to what the ledger already has.
        (f"{RACE_ID}:place:05:4300", 10_000, None),
        (f"{RACE_ID}:place:05:4400", 10_000, "race_limit"),
        ("2026010506010101:win:01:99300", 10_000, None),
        ("2026010506010101:win:01:99400", 10_000, "year_limit"),
        ("2026122606010101:win:01:300", 1_000, None),
        ("2026122606010101:win:01:400", 1_000, "day_limit"),
    ],
)
def test_the_command_applies_every_limit(
    config: Path, ledger: Path, reached: list[str], spent: str, daily_limit: int, reason: str | None
) -> None:
    config.write_text(SETTINGS.replace("= 1000", f"= {daily_limit}"), encoding="utf-8")
    ledger.write_bytes(ledger_bytes(spent))

    result = _run(config, ledger)

    assert bool(reached) == (reason is None)
    if reason is not None:
        assert f"{reason}:" in result.output


@pytest.mark.parametrize("held", ["ledger", "purchase"])
def test_a_race_is_not_settled_while_a_purchase_runs(config: Path, ledger: Path, held: str) -> None:
    journal = _send(config, "unknown")
    lock = lock_beside(ledger) if held == "ledger" else FileLock(journal.lock_path)
    with lock:
        result = _resolve(config, ledger, "accepted")

    assert result.exit_code == 1
    assert "held by another process" in " ".join(result.output.split())
    assert [race.outcome for race in journal.sent_races()] == ["unknown"]


def _workflow_that(
    monkeypatch: pytest.MonkeyPatch, *, report: PurchaseReport | None, before: Callable[[], None]
) -> None:
    def run(*_: object) -> PurchaseReport:
        before()
        if report is None:
            raise KeyboardInterrupt
        return report

    monkeypatch.setattr("purchasing.workflow.PurchaseWorkflow.run", run)


@pytest.mark.parametrize(
    ("outcome", "in_ledger", "code", "message"),
    [
        (None, False, 130, "interrupted"),
        ("unknown", False, 3, "Do not buy it again"),
        ("not_accepted", False, 1, "was not bought"),
        ("accepted", False, 3, "not in the ledger"),
        ("accepted", True, 0, "is in the ledger"),
    ],
)
def test_an_interrupted_run_reports_what_is_on_record(
    config: Path,
    ledger: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: Outcome | None,
    in_ledger: bool,
    code: int,
    message: str,
) -> None:
    def before() -> None:
        if outcome is not None:
            _send(config, outcome)
        if in_ledger:
            ledger.write_bytes(ledger_bytes(*(f"{RACE_ID}:{bet}" for bet in BETS)))

    _workflow_that(monkeypatch, report=None, before=before)
    asyncio_log = logging.getLogger("asyncio")
    monkeypatch.setattr(asyncio_log, "level", asyncio_log.level)

    result = _run(config, ledger)

    assert result.exit_code == code, result.output
    assert not asyncio_log.isEnabledFor(logging.ERROR)
    assert message in " ".join(result.output.split())


def test_an_interrupted_run_without_output_still_says_that_a_person_is_needed(
    config: Path, ledger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise OSError("closed")

    def before() -> None:
        _send(config, "unknown")
        monkeypatch.setattr(typer, "echo", fail)

    _workflow_that(monkeypatch, report=None, before=before)

    assert _run(config, ledger).exit_code == 3


@pytest.mark.parametrize(
    ("report", "code"),
    [
        (PurchaseReport("accepted", recorded=True), 0),
        (PurchaseReport("accepted", recorded=False), 3),
        (PurchaseReport("unknown", recorded=False, reason="receipt_differs"), 3),
        (PurchaseReport("not_accepted", recorded=False, reason="stopped"), 1),
    ],
)
@pytest.mark.parametrize("output_works", [True, False])
def test_the_exit_code_follows_the_outcome_even_without_output(
    config: Path,
    ledger: Path,
    monkeypatch: pytest.MonkeyPatch,
    report: PurchaseReport,
    code: int,
    output_works: bool,
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise OSError("closed")

    def before() -> None:
        if not output_works:
            monkeypatch.setattr(typer, "echo", fail)

    _workflow_that(monkeypatch, report=report, before=before)

    assert _run(config, ledger).exit_code == code


GUARDED = ["run", "enable", "resume", "resolve", "register-credentials", "check-credentials"]


@pytest.mark.parametrize("command", [*GUARDED, "stop", "disable"])
def test_an_agent_terminal_can_only_make_things_safer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    # The real site with its fixed directories, below a home directory made for this test.
    for name in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(ipat_site, "open_ipat_site", lambda *_: pytest.fail("opened"))
    monkeypatch.setattr(windows_secret, "unprotect", lambda _: pytest.fail("decrypted"))
    ledger = tmp_path / "ledger.jsonl"
    arguments = {
        "run": _arguments(ROOT / "configs" / "purchase.toml", ledger, BETS, "auto"),
        "resolve": _resolve_arguments(ROOT / "configs" / "purchase.toml", ledger, "accepted"),
    }.get(command) or [
        "purchase",
        command,
        "--purchase-config",
        str(ROOT / "configs" / "purchase.toml"),
    ]

    result = CliRunner().invoke(app, arguments)

    if command in GUARDED:
        assert result.exit_code == 1
        assert "your own PowerShell window" in " ".join(result.output.split())
        assert list(tmp_path.iterdir()) == []
    else:
        assert result.exit_code == 0, result.output


def test_a_person_is_not_taken_for_an_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.delenv("CLAUDECODE", raising=False)

    result = _invoke("enable", ROOT / "configs" / "purchase.toml")

    assert result.exit_code == 0, result.output
    assert (tmp_path / ".keiba-ai" / "purchase" / "enabled").is_file()


def test_a_missing_ledger_is_refused_without_leaving_a_lock(config: Path, ledger: Path) -> None:
    ledger.unlink()

    result = _run(config, ledger)

    assert result.exit_code == 1
    assert "the ledger does not exist" in result.output
    assert not ledger.with_name("ledger.jsonl.lock").exists()


def test_a_purchase_and_a_record_by_hand_exclude_each_other(config: Path, ledger: Path) -> None:
    _invoke("enable", config)
    before = ledger.read_bytes()
    with lock_beside(ledger):
        bought = _run(config, ledger)
        recorded = CliRunner().invoke(
            app,
            [
                "model",
                "record-purchases",
                "--ledger",
                str(ledger),
                "--bet",
                f"{RACE_ID}:win:01:100",
            ],
        )

    for result in (bought, recorded):
        assert result.exit_code == 1
        assert "held by another process" in result.output
    assert ledger.read_bytes() == before


@pytest.mark.parametrize("recorded_before", [False, True])
def test_a_person_confirms_a_purchase(config: Path, ledger: Path, recorded_before: bool) -> None:
    journal = _send(config, None)
    if recorded_before:
        ledger.write_bytes(ledger_bytes(*(f"{RACE_ID}:{bet}" for bet in BETS)))

    result = _resolve(config, ledger, "accepted")

    assert result.exit_code == 0, result.output
    assert [race.outcome for race in journal.sent_races()] == ["accepted"]
    assert parse_ledger(ledger.read_bytes()).race_spent_yen(RACE_ID) == 700
    assert parse_ledger(ledger.read_bytes()).confirmations == (NOW,)


def test_a_person_finds_no_purchase(config: Path, ledger: Path) -> None:
    journal = _send(config, "unknown")
    before = ledger.read_bytes()

    result = _resolve(config, ledger, "not-accepted")

    assert result.exit_code == 0, result.output
    assert [race.outcome for race in journal.sent_races()] == ["not_accepted"]
    assert ledger.read_bytes() == before


def test_a_person_takes_back_a_mistaken_answer(config: Path, ledger: Path) -> None:
    journal = _send(config, "unknown")
    assert _resolve(config, ledger, "accepted").exit_code == 0

    corrected = _resolve(config, ledger, "not-accepted")

    assert corrected.exit_code == 0, corrected.output
    assert "delete their lines by hand" in corrected.output
    assert [race.outcome for race in journal.sent_races()] == ["not_accepted"]


def test_purchases_by_hand_are_not_to_be_deleted(config: Path, ledger: Path) -> None:
    # Nothing was bought by the system, so the person bought the same bets by hand.
    _send(config, "unknown")
    ledger.write_bytes(ledger_bytes(*(f"{RACE_ID}:{bet}" for bet in BETS)))

    result = _resolve(config, ledger, "not-accepted")

    assert result.exit_code == 0, result.output
    assert "delete" not in result.output


def test_a_lost_ledger_entry_can_be_added_later(config: Path, ledger: Path) -> None:
    _send(config, "accepted")

    assert _resolve(config, ledger, "accepted").exit_code == 0
    assert parse_ledger(ledger.read_bytes()).race_spent_yen(RACE_ID) == 700
    assert _resolve(config, ledger, "accepted").exit_code == 0
    assert parse_ledger(ledger.read_bytes()).race_spent_yen(RACE_ID) == 700


def test_a_person_corrects_a_race_that_the_system_took_for_not_bought(
    config: Path, ledger: Path
) -> None:
    journal = _send(config, "not_accepted")

    assert _resolve(config, ledger, "accepted").exit_code == 0
    assert [race.outcome for race in journal.sent_races()] == ["accepted"]
    assert parse_ledger(ledger.read_bytes()).race_spent_yen(RACE_ID) == 700
    assert _resolve(config, ledger, "not-accepted").exit_code == 0


@pytest.mark.parametrize("outcome", ["unknown", "accepted"])
def test_a_partly_recorded_race_is_completed_by_the_person(
    config: Path, ledger: Path, outcome: Outcome
) -> None:
    journal = _send(config, outcome)
    ledger.write_bytes(ledger_bytes(f"{RACE_ID}:win:03:100"))

    result = _resolve(config, ledger, "accepted")

    assert result.exit_code == 1
    assert "only some of the bets" in result.output
    assert [race.outcome for race in journal.sent_races()] == [outcome]
    # Following the printed advice settles the race.
    ledger.write_bytes(ledger_bytes(*(f"{RACE_ID}:{bet}" for bet in BETS)))
    assert _resolve(config, ledger, "accepted").exit_code == 0
    assert [race.outcome for race in journal.sent_races()] == ["accepted"]


def test_the_same_bet_bought_by_hand_before_is_not_the_sent_one(config: Path, ledger: Path) -> None:
    _send(config, "unknown")
    by_hand = [f"{RACE_ID}:win:03:100", f"{RACE_ID}:place:05:300"]
    ledger.write_bytes(ledger_bytes(*by_hand, confirmed=NOW - timedelta(hours=1)))

    result = _resolve(config, ledger, "accepted")

    assert result.exit_code == 0, result.output
    assert parse_ledger(ledger.read_bytes()).race_spent_yen(RACE_ID) == 1_100


@pytest.mark.parametrize("outcome", [None, "unknown", "accepted"])
def test_a_record_cut_off_by_a_power_failure_can_be_settled(
    config: Path, ledger: Path, outcome: Outcome | None
) -> None:
    _invoke("enable", config)
    _send(config, outcome)
    (config.parent / "state" / "races" / f"{RACE_ID}.sending.json").write_bytes(b"")

    blocked = _run(config, ledger)
    assert blocked.exit_code == 1
    assert "cannot be read" in blocked.output
    assert _resolve(config, ledger, "accepted").exit_code == 1

    settled = _resolve(config, ledger, "not-accepted")
    assert settled.exit_code == 0, settled.output
    # What the ledger has for this race was really bought.
    assert "delete" not in settled.output
    assert "already_sent" in _run(config, ledger).output


def test_a_race_that_was_not_sent_cannot_be_resolved(config: Path, ledger: Path) -> None:
    result = _resolve(config, ledger, "accepted")

    assert result.exit_code == 1
    assert "was not sent" in result.output


def test_an_unforeseen_error_shows_only_its_kind(
    config: Path, ledger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise LookupError(ANSWERS[1])

    _invoke("enable", config)
    monkeypatch.setattr(windows_secret, "unprotect", fail)
    monkeypatch.setattr(ipat_site, "open_ipat_site", lambda *_: None)
    (config.parent / "secret").mkdir()
    (config.parent / "secret" / "credentials").write_bytes(b"x")

    result = _run(config, ledger)

    assert result.exit_code == 1
    assert "unexpected LookupError at test_purchase_cli.py" in result.output
    _assert_hidden(result.output)
