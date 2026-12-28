"""Tests for the race-day command: wiring, log file, exit codes and secrets."""

import io
import sys
from concurrent.futures import Future
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from cli.race_day import RetrieverOperations
from domain.race_key import RaceKey
from jra_van_retriever.acquisition.odds_archive import CaptureResult
from jra_van_retriever.workflows.race_day_odds import CaptureReport
from main import app

_REPOSITORY_CONFIG = Path("configs/jvlink.toml")
_DATE = date(2026, 12, 26)


@pytest.fixture
def configs(tmp_path: Path) -> list[str]:
    data = tmp_path / "data.toml"
    data.write_text(
        '[paths]\nraw_db = "race.db"\nprocessed_dir = "processed"\njvlink_runtime_dir = "run"\n',
        encoding="utf-8",
    )
    jvlink = tmp_path / "jvlink.toml"
    jvlink.write_text(
        _REPOSITORY_CONFIG.read_text(encoding="utf-8").replace(
            "~/.keiba-ai/discord-webhook-url", (tmp_path / "webhook").as_posix()
        ),
        encoding="utf-8",
    )
    return ["--data-config", str(data), "--jvlink-config", str(jvlink)]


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
