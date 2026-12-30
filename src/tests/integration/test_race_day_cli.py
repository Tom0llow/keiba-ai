"""Tests for the race-day command: wiring, log file, exit codes and secrets."""

import io
import sqlite3
import sys
from collections.abc import Iterator
from concurrent.futures import Future
from contextlib import closing, contextmanager
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from cli.race_day import RetrieverOperations
from domain.race_key import RaceKey
from jra_van_retriever.acquisition.acquisition_lock import RaceDayRunLock
from jra_van_retriever.acquisition.jvlink_runner import (
    JVLinkExecutionResult,
    JVLinkToSQLiteRunner,
)
from jra_van_retriever.acquisition.odds_archive import CaptureResult
from jra_van_retriever.config.profiles import ProfitReportProfile
from jra_van_retriever.workflows.race_day_odds import CaptureReport
from main import app
from models.betting.purchase_ledger import append_entries, new_ledger, parse_bet
from tests.payout_fixtures import payout_row

_REPOSITORY_CONFIG = Path("configs/jvlink.toml")
_DATE = date(2026, 12, 26)
_JST = ZoneInfo("Asia/Tokyo")
_PROFIT_RACE = "2027011006010412"


@pytest.fixture
def configs(tmp_path: Path) -> list[str]:
    data = tmp_path / "data.toml"
    data.write_text(
        '[paths]\nraw_db = "race.db"\nprocessed_dir = "processed"\njvlink_runtime_dir = "run"\n',
        encoding="utf-8",
    )
    jvlink = tmp_path / "jvlink.toml"
    # Without the profit section; ``profit_configs`` adds one that points to test files only.
    jvlink.write_text(
        _REPOSITORY_CONFIG.read_text(encoding="utf-8")
        .split("\n[profit_report]\n")[0]
        .replace("~/.keiba-ai/discord-webhook-url", (tmp_path / "webhook").as_posix())
        + "\n",
        encoding="utf-8",
    )
    # A real address left here could receive a notice from a test.
    assert ProfitReportProfile.from_toml(jvlink) is None
    assert "~/.keiba-ai" not in jvlink.read_text(encoding="utf-8")
    return ["--data-config", str(data), "--jvlink-config", str(jvlink)]


def _store(database: Path, table: str, *rows: dict[str, object]) -> None:
    columns = list(rows[0])
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(f'{name} TEXT' for name in columns)})"
        )
        connection.executemany(
            f"INSERT INTO {table} VALUES ({', '.join('?' for _ in columns)})",
            [tuple(row.values()) for row in rows],
        )


def _card(race_id: str, hasso: str = "1625", kubun: str = "7") -> dict[str, object]:
    key = dict(list(payout_row(race_id).items())[:6])
    return {**key, "headDataKubun": kubun, "HassoTime": hasso}


@pytest.fixture
def profit_configs(configs: list[str], tmp_path: Path) -> list[str]:
    """Configure the profit notice with a real raw database, ledger and seed setting."""
    race = _PROFIT_RACE
    _store(tmp_path / "race.db", "NL_RA_RACE", _card(race))
    _store(tmp_path / "race.db", "NL_HR_PAY", payout_row(race))
    confirmed_at = datetime(2027, 1, 10, 16, 24, tzinfo=_JST)
    (tmp_path / "ledger.jsonl").write_bytes(
        append_entries(
            new_ledger(),
            [parse_bet(f"{race}:win:07:100", recorded_at=confirmed_at)],
            confirmed_at=confirmed_at,
        )
    )
    (tmp_path / "seed.xml").write_text(
        "<JVLinkToSQLiteSetting><Details>"
        "<JVNormalUpdateSetting><IsEnabled>true</IsEnabled><DataSpecSettings/>"
        "</JVNormalUpdateSetting>"
        "<JVSetupDataUpdateSetting><IsEnabled>true</IsEnabled><DataSpecSettings/>"
        "</JVSetupDataUpdateSetting>"
        "<JVRealTimeDataUpdateSetting><IsEnabled>false</IsEnabled><DataSpecSettings>"
        "<JVDataSpecSetting><IsEnabled>false</IsEnabled><DataSpec>0B12</DataSpec>"
        "<JVKaisaiDateKey><KaisaiDate>2026-03-02T00:00:00</KaisaiDate></JVKaisaiDateKey>"
        "</JVDataSpecSetting></DataSpecSettings></JVRealTimeDataUpdateSetting>"
        "</Details></JVLinkToSQLiteSetting>",
        encoding="utf-8",
    )
    (tmp_path / "jvlink.exe").touch()
    jvlink = Path(configs[3])
    jvlink.write_text(
        jvlink.read_text(encoding="utf-8")
        .replace("C:/JVLinkToSQLite/JVLinkToSQLite.exe", "jvlink.exe")
        .replace("C:/JVLinkToSQLite/setting.xml", "seed.xml")
        + '\n[profit_report]\npurchase_ledger = "ledger.jsonl"\n'
        'webhook_url_file = "profit-webhook"\n',
        encoding="utf-8",
    )
    return configs


def _accept(sent: bool) -> Future[bool]:
    future: Future[bool] = Future()
    future.set_result(sent)
    return future


@pytest.mark.parametrize("code", [0, 1])
def test_run_reports_the_result_and_keeps_all_output_in_the_daily_log(
    configs: list[str], tmp_path: Path, code: int
) -> None:
    def run(_self: object) -> int:
        print("標準出力 �")
        print("standard error", file=sys.stderr)
        return code

    logs = tmp_path / "run" / "race-day" / "logs"
    logs.mkdir(parents=True)
    (logs / "run-20200101.log").touch()
    (logs / "notes.log").touch()

    with (
        patch("cli.race_day.DataRetriever.from_toml"),
        patch("cli.race_day.RaceDayAutomation.run", run),
    ):
        first = CliRunner().invoke(app, ["race-day", "run", *configs])
        second = CliRunner().invoke(app, ["race-day", "run", *configs])

    assert (first.exit_code, second.exit_code) == (code, code)
    assert first.stdout == ""
    today = datetime.now(ZoneInfo("Asia/Tokyo"))
    assert {path.name for path in logs.iterdir()} == {f"run-{today:%Y%m%d}.log", "notes.log"}
    lines = (logs / f"run-{today:%Y%m%d}.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 8
    assert lines[0].startswith("race-day run started at ")
    assert lines[1:4] == [
        "標準出力 �",
        "standard error",
        f"race-day run ended with exit code {code}",
    ]


def test_run_continues_without_a_log_file(configs: list[str], tmp_path: Path) -> None:
    (tmp_path / "run").write_text("not a directory", encoding="utf-8")
    run = Mock(return_value=0)

    with (
        patch("cli.race_day.DataRetriever.from_toml"),
        patch("cli.race_day.RaceDayAutomation.run", run),
    ):
        result = CliRunner().invoke(app, ["race-day", "run", *configs])

    assert result.exit_code == 0
    run.assert_called_once()
    assert "race-day log not opened" in result.stderr


def test_a_full_disk_does_not_stop_the_run(configs: list[str]) -> None:
    done: list[str] = []

    def run(_self: object) -> int:
        print("text that the disk refuses", flush=True)
        print("error text", file=sys.stderr)
        done.append("captured")
        return 0

    class FullDisk(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(28, "No space left on device")

        def close(self) -> None:
            raise OSError(28, "No space left on device")

    with (
        patch("cli.race_day.RaceDayAutomation.run", run),
        patch("pathlib.Path.open", return_value=FullDisk()),
        # The settings are read through the same patched method.
        patch("cli.race_day._settings", return_value=Mock(webhook_url_file=Path("unused"))),
        patch("cli.race_day.DataPaths.from_toml", return_value=Mock(jvlink_runtime_dir=Path("."))),
        patch("pathlib.Path.mkdir"),
        patch("cli.race_day._remove_old_logs"),
    ):
        result = CliRunner().invoke(app, ["race-day", "run", *configs])

    assert result.exit_code == 0
    assert done == ["captured"]


def test_an_interrupted_run_exits_with_130(configs: list[str]) -> None:
    with (
        patch("cli.race_day.DataRetriever.from_toml"),
        patch("cli.race_day.RaceDayAutomation.run", side_effect=KeyboardInterrupt),
    ):
        result = CliRunner().invoke(app, ["race-day", "run", *configs])

    assert result.exit_code == 130


@pytest.mark.parametrize("command", ["run", "test-notification"])
def test_commands_need_the_automation_section(
    configs: list[str], tmp_path: Path, command: str
) -> None:
    path = tmp_path / "jvlink.toml"
    head = path.read_text(encoding="utf-8").split("\n[race_day_automation]\n")[0]
    path.write_text(head, encoding="utf-8")
    options = configs if command == "run" else configs[2:]

    result = CliRunner().invoke(app, ["race-day", command, *options])

    assert result.exit_code == 2
    if command == "run":
        (log,) = (tmp_path / "run" / "race-day" / "logs").iterdir()
        assert "has no [race_day_automation] section" in log.read_text(encoding="utf-8")


def test_a_missing_executable_is_logged_and_announced(configs: list[str], tmp_path: Path) -> None:
    path = tmp_path / "jvlink.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "C:/JVLinkToSQLite/JVLinkToSQLite.exe", (tmp_path / "missing.exe").as_posix()
        ),
        encoding="utf-8",
    )
    future: Future[bool] = Future()
    future.set_result(True)
    noon = datetime(2026, 12, 26, 12, 0, tzinfo=ZoneInfo("Asia/Tokyo"))

    with (
        patch("cli.race_day.DiscordNotifier.send", return_value=future) as send,
        patch(
            "jra_van_retriever.workflows.race_day_automation.RaceDayAutomation._now",
            return_value=noon,
        ),
    ):
        results = [CliRunner().invoke(app, ["race-day", "run", *configs]) for _ in range(2)]

    assert [result.exit_code for result in results] == [1, 1]
    (log,) = (tmp_path / "run" / "race-day" / "logs").iterdir()
    assert "JVLinkToSQLite executable does not exist" in log.read_text(encoding="utf-8")
    # The second start knows that the failure was announced.
    send.assert_called_once()
    assert "FileNotFoundError" in send.call_args.args[0]
    assert "missing.exe" not in send.call_args.args[0]


def test_an_old_log_in_use_does_not_disable_the_log(configs: list[str], tmp_path: Path) -> None:
    logs = tmp_path / "run" / "race-day" / "logs"
    logs.mkdir(parents=True)
    (logs / "run-20200101.log").touch()

    with (
        patch("cli.race_day.RaceDayAutomation.run", return_value=0),
        patch("pathlib.Path.unlink", side_effect=PermissionError("in use")),
    ):
        result = CliRunner().invoke(app, ["race-day", "run", *configs])

    assert result.exit_code == 0
    assert len(list(logs.iterdir())) == 2


@pytest.mark.parametrize(("sent", "code"), [(True, 0), (False, 1)])
def test_test_notification_reports_whether_it_was_accepted(
    configs: list[str], sent: bool, code: int
) -> None:
    future: Future[bool] = Future()
    future.set_result(sent)

    with patch("cli.race_day.DiscordNotifier.send", return_value=future) as send:
        result = CliRunner().invoke(app, ["race-day", "test-notification", *configs[2:]])

    assert result.exit_code == code
    send.assert_called_once()


@contextmanager
def _evening(
    code: int = 0, hour: int = 16, minute: int = 40, second: int = 0, day: int = 10
) -> Iterator[Mock]:
    """Run after the day's captures; yield the fake sender, which records its webhook file."""
    evening = datetime(2027, 1, day, hour, minute, second, tzinfo=_JST)
    with (
        patch("cli.race_day.RaceDayAutomation.run", return_value=code),
        patch("cli.profit_report._clock", return_value=evening),
        patch("cli.profit_report.DiscordNotifier") as notifier,
    ):
        notifier.return_value.send.side_effect = lambda _text: _accept(True)
        yield notifier


@pytest.mark.parametrize("code", [0, 1])
def test_run_sends_the_profit_once_to_its_own_webhook(
    profit_configs: list[str], tmp_path: Path, code: int
) -> None:
    with _evening(code) as notifier:
        results = [CliRunner().invoke(app, ["race-day", "run", *profit_configs]) for _ in range(2)]

    assert [result.exit_code for result in results] == [code, code]
    assert {call.args for call in notifier.call_args_list} == {
        ((tmp_path / "profit-webhook").resolve(),)
    }
    notifier.return_value.send.assert_called_once()
    text = notifier.return_value.send.call_args.args[0]
    assert "購入 100円 → 受取 480円\n**収支 +380円** (回収率480.0%)" in text
    (log,) = (tmp_path / "run" / "race-day" / "logs").iterdir()
    content = log.read_text(encoding="utf-8")
    assert content.count("profit report: 20270110 sent") == 1
    assert "380" not in content
    assert "ledger.jsonl" not in content


@contextmanager
def _jvlink(*rows: dict[str, object]) -> Iterator[Mock]:
    """Answer each 0B12 request by writing the rows into the database that it names."""

    def execute(
        runner: JVLinkToSQLiteRunner, _setting: Path, *, skip_last_modified_update: bool
    ) -> JVLinkExecutionResult:
        assert skip_last_modified_update
        # A hung process must not hold the run lock until the next race day.
        assert runner._timeout_seconds == 30.0
        _store(runner._database, "RT_HR_PAY", *rows)
        return JVLinkExecutionResult({})

    module = "jra_van_retriever.acquisition.jvlink_runner.JVLinkToSQLiteRunner"
    with (
        patch(f"{module}.assert_not_running"),
        patch(f"{module}.execute", autospec=True, side_effect=execute) as run,
    ):
        yield run


def test_the_evening_settles_a_provisional_payout_and_keeps_it(
    profit_configs: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_db = tmp_path / "race.db"
    with closing(sqlite3.connect(raw_db)) as database, database:
        database.execute("DELETE FROM NL_HR_PAY")
    before = raw_db.read_bytes()

    with _evening() as notifier, _jvlink(payout_row(_PROFIT_RACE, kubun="1")) as execute:
        for _ in range(2):
            assert CliRunner().invoke(app, ["race-day", "run", *profit_configs]).exit_code == 0

    execute.assert_called_once()
    notifier.return_value.send.assert_called_once()
    text = notifier.return_value.send.call_args.args[0]
    assert "購入 100円 → 受取 480円" in text
    assert "速報の払戻を含みます" in text
    assert raw_db.read_bytes() == before

    # The next morning still settles the day from the stored payouts, or skips a start that
    # cannot read them; both are no news.
    payouts = tmp_path / "run" / "race-day" / "payouts-20270110.json"
    original = Path.read_bytes

    def refuse(path: Path) -> bytes:
        if path == payouts:
            raise PermissionError(13, "in use")
        return original(path)

    for unreadable in (False, True, False):
        with _evening(day=11, hour=6, minute=5) as notifier, monkeypatch.context() as held:
            if unreadable:
                held.setattr(Path, "read_bytes", refuse)
            assert CliRunner().invoke(app, ["race-day", "run", *profit_configs]).exit_code == 0
        notifier.return_value.send.assert_not_called()
    assert payouts.exists()


def test_a_race_cancelled_on_its_card_is_refunded(
    profit_configs: list[str], tmp_path: Path
) -> None:
    raw_db = tmp_path / "race.db"
    cancelled = _PROFIT_RACE[:-2] + "11"
    _store(raw_db, "NL_RA_RACE", _card(cancelled, "1545", "9"))
    recorded_at = datetime(2027, 1, 10, 16, 30, tzinfo=_JST)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_bytes(
        append_entries(
            ledger.read_bytes(),
            [parse_bet(f"{cancelled}:trio:01-02-03:700", recorded_at=recorded_at)],
            confirmed_at=recorded_at,
        )
    )

    with _evening() as notifier:
        CliRunner().invoke(app, ["race-day", "run", *profit_configs])

    text = notifier.return_value.send.call_args.args[0]
    assert "購入 800円 → 受取 1,180円 (うち返還 700円)" in text
    assert "買ったレース 2、当たったレース 1" in text


def test_a_race_cancelled_only_in_the_provisional_feed_is_refunded(
    profit_configs: list[str], tmp_path: Path
) -> None:
    with closing(sqlite3.connect(tmp_path / "race.db")) as database, database:
        database.execute("DELETE FROM NL_HR_PAY")

    def execute(
        runner: JVLinkToSQLiteRunner, _setting: Path, *, skip_last_modified_update: bool
    ) -> JVLinkExecutionResult:
        _store(runner._database, "RT_RA_RACE", _card(_PROFIT_RACE, kubun="9"))
        return JVLinkExecutionResult({})

    module = "jra_van_retriever.acquisition.jvlink_runner.JVLinkToSQLiteRunner"
    with (
        _evening() as notifier,
        patch(f"{module}.assert_not_running"),
        patch(f"{module}.execute", autospec=True, side_effect=execute),
    ):
        CliRunner().invoke(app, ["race-day", "run", *profit_configs])

    text = notifier.return_value.send.call_args.args[0]
    assert "購入 100円 → 受取 100円 (うち返還 100円)" in text


def test_a_delayed_last_race_is_waited_for(profit_configs: list[str], tmp_path: Path) -> None:
    raw_db = tmp_path / "race.db"
    with closing(sqlite3.connect(raw_db)) as database, database:
        database.execute("DELETE FROM NL_HR_PAY")
    # 16:25 on the card, announced as 16:55 at 16:10.
    change = _card(_PROFIT_RACE) | {
        "headDataKubun": "1",
        "headMakeDate": "20270110",
        "HappyoTime": "01101610",
        "TCInfoAfterJi": "16",
        "TCInfoAfterFun": "55",
        "TCInfoBeforeJi": "16",
        "TCInfoBeforeFun": "25",
    }
    _store(raw_db, "ARCHIVE_TC_INFO", change)

    def start(hour: int, minute: int, second: int = 0) -> tuple[int, int]:
        with (
            _evening(hour=hour, minute=minute, second=second) as notifier,
            _jvlink(payout_row(_PROFIT_RACE, kubun="1")) as execute,
        ):
            CliRunner().invoke(app, ["race-day", "run", *profit_configs])
        return execute.call_count, notifier.return_value.send.call_count

    # Captures remain at 16:40; none is left at 16:54:30, but the race has not started.
    assert start(16, 40) == (0, 0)
    assert start(16, 54, 30) == (0, 0)
    # The ledger was confirmed at 16:24, before the sales of the delayed race closed.
    assert start(17, 5) == (1, 0)
    assert start(18, 50) == (0, 1)


def test_a_capture_that_may_still_run_late_goes_first(profit_configs: list[str]) -> None:
    path = Path(profit_configs[3])
    # The 16:23 capture may then run until 16:27, after the start of its race.
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "late_tolerance_seconds = 60", "late_tolerance_seconds = 240"
        ),
        encoding="utf-8",
    )
    calls = []
    for minute in (26, 28):
        with _evening(minute=minute) as notifier:
            CliRunner().invoke(app, ["race-day", "run", *profit_configs])
        calls.append(notifier.return_value.send.call_count)

    assert calls == [0, 1]


def test_an_invalid_profit_section_never_stops_the_captures(
    profit_configs: list[str], tmp_path: Path
) -> None:
    path = Path(profit_configs[3])
    path.write_text(
        path.read_text(encoding="utf-8").replace('purchase_ledger = "ledger.jsonl"\n', ""),
        encoding="utf-8",
    )

    with patch("cli.race_day.RaceDayAutomation.run", return_value=0) as run:
        result = CliRunner().invoke(app, ["race-day", "run", *profit_configs])

    assert result.exit_code == 0
    run.assert_called_once()
    (log,) = (tmp_path / "run" / "race-day" / "logs").iterdir()
    assert "purchase_ledger must be a non-empty string" in log.read_text(encoding="utf-8")


def test_run_without_the_profit_section_never_loads_the_profit_step(configs: list[str]) -> None:
    with (
        patch("cli.race_day.RaceDayAutomation.run", return_value=0),
        patch("cli.profit_report.send_due_profit_reports") as send,
    ):
        result = CliRunner().invoke(app, ["race-day", "run", *configs])

    assert result.exit_code == 0
    send.assert_not_called()


@pytest.mark.parametrize("code", [0, 1])
def test_a_failing_profit_step_keeps_the_exit_code(
    profit_configs: list[str], tmp_path: Path, code: int
) -> None:
    (tmp_path / "race.db").write_text("not a database", encoding="utf-8")

    with _evening(code) as notifier:
        result = CliRunner().invoke(app, ["race-day", "run", *profit_configs])

    assert result.exit_code == code
    notifier.return_value.send.assert_not_called()
    (log,) = (tmp_path / "run" / "race-day" / "logs").iterdir()
    assert "profit report: failed" in log.read_text(encoding="utf-8")


def test_another_active_run_skips_the_profit_step(
    profit_configs: list[str], tmp_path: Path
) -> None:
    with RaceDayRunLock(tmp_path / "race.db"), _evening() as notifier:
        result = CliRunner().invoke(app, ["race-day", "run", *profit_configs])

    assert result.exit_code == 0
    notifier.return_value.send.assert_not_called()


def test_an_interrupted_capture_run_does_not_start_the_profit_step(
    profit_configs: list[str],
) -> None:
    with (
        patch("cli.race_day.RaceDayAutomation.run", side_effect=KeyboardInterrupt),
        patch("cli.profit_report.send_due_profit_reports") as send,
    ):
        result = CliRunner().invoke(app, ["race-day", "run", *profit_configs])

    assert result.exit_code == 130
    send.assert_not_called()


def test_report_profit_prints_the_notice_without_sending_or_storing(
    profit_configs: list[str], tmp_path: Path
) -> None:
    (tmp_path / "jvlink.exe").unlink()

    with (
        _evening() as notifier,
        patch("jra_van_retriever.acquisition.jvlink_runner.JVLinkToSQLiteRunner.execute") as run,
    ):
        result = CliRunner().invoke(
            app, ["race-day", "report-profit", "--date", "2027-01-10", *profit_configs]
        )

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("## 📊 1月10日の収支\n購入 100円 → 受取 480円\n")
    notifier.assert_not_called()
    run.assert_not_called()
    assert not (tmp_path / "run").exists()


def test_report_profit_fails_without_the_raw_database_or_for_a_later_day(
    profit_configs: list[str], tmp_path: Path
) -> None:
    (tmp_path / "race.db").unlink()

    with _evening():
        results = [
            CliRunner().invoke(app, ["race-day", "report-profit", "--date", day, *profit_configs])
            for day in ("2027-01-10", "2028-01-10")
        ]

    assert [result.exit_code for result in results] == [1, 1]
    assert "raw race database does not exist" in results[0].stderr
    assert "the date must not be after today" in results[1].stderr


@pytest.mark.parametrize(
    "arguments", [["report-profit", "--date", "2027-01-10"], ["test-notification", "--profit"]]
)
def test_the_profit_commands_need_the_profit_section(
    configs: list[str], arguments: list[str]
) -> None:
    result = CliRunner().invoke(app, ["race-day", *arguments, *configs[2:]])

    assert result.exit_code == 2
    assert "profit_report" in result.output


def test_test_notification_reaches_the_profit_webhook_only_when_asked(
    profit_configs: list[str], tmp_path: Path
) -> None:
    with patch("cli.race_day.DiscordNotifier") as notifier:
        notifier.return_value.send.side_effect = lambda _text: _accept(True)
        for option in (["--profit"], []):
            result = CliRunner().invoke(
                app, ["race-day", "test-notification", *option, *profit_configs[2:]]
            )
            assert result.exit_code == 0

    assert [call.args[0] for call in notifier.call_args_list] == [
        (tmp_path / "profit-webhook").resolve(),
        (tmp_path / "webhook").resolve(),
    ]
    assert "収支" in notifier.return_value.send.call_args_list[0].args[0]


def test_operations_use_the_run_lock_the_timeout_and_the_parquet_publisher(
    configs: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    data_config, jvlink_config = Path(configs[1]), Path(configs[3])
    capture = CaptureReport(
        "capture-id",
        RaceKey(_DATE, "06", "05", "08", "11"),
        5,
        {"0B42": CaptureResult("archived", "ok"), "0B41": CaptureResult("failed", "error")},
    )
    reported: list[CaptureReport] = []

    with (
        patch("cli.race_day.DataRetriever.from_toml") as create,
        patch("cli.race_day.SnapshotBuilder.from_toml") as builder,
        patch("cli.race_day.process_with_image_name_exists", return_value=True) as exists,
    ):
        retriever = create.return_value
        operations = RetrieverOperations(data_config, jvlink_config)
        create.assert_not_called()
        operations.recover()
        operations.refresh(540.0)
        assert operations.pending(_DATE) is retriever.race_day_pending.return_value
        plan, at = Mock(), Mock()
        late = operations.is_late(plan, at)
        assert late is retriever.race_day_capture_is_late.return_value
        retriever.race_day_capture_is_late.assert_called_once_with(plan, at)
        operations.capture(_DATE, reported.append, 3, True)
        assert operations.agent_running()

    retriever.recover_race_day_odds.assert_called_once_with(within_race_day_run=True)
    assert [call.kwargs["timeout_seconds"] for call in create.call_args_list] == [None, 540.0]
    # The automatic refresh never publishes a complete snapshot.
    retriever.retrieve_latest.assert_called_once_with(within_race_day_run=True)
    options = retriever.retrieve_race_day_odds.call_args.kwargs
    assert options["publisher"] is builder.return_value.update_race
    assert options["run_lock_held"] is True
    assert options["max_consecutive_failures"] == 3
    assert options["resuming"] is True
    options["reporter"](capture)
    assert reported == [capture]
    assert capsys.readouterr().out == (
        f"race-day-odds capture capture-id {capture.race_key} -5m 0B41=failed 0B42=archived\n"
    )
    exists.assert_called_once_with("JVLinkAgent.exe")
