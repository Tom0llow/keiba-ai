"""Tests for the local JVLinkToSQLite subprocess boundary."""

import io
import itertools
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from jra_van_retriever.acquisition.jvlink_runner import (
    JVLinkExecutionResult,
    JVLinkToSQLiteError,
    JVLinkToSQLiteRunner,
    JVLinkToSQLiteTerminationError,
)
from jra_van_retriever.acquisition.windows_process import ProcessInspectionError

_RUNNER = "jra_van_retriever.acquisition.jvlink_runner"


class _CompletedProcess:
    def __init__(self, output: str, returncode: int) -> None:
        self.stdout = io.StringIO(output)
        self._returncode = returncode
        self.killed = False

    def poll(self) -> int:
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode

    def kill(self) -> None:
        self.killed = True


class _RunningProcess:
    def __init__(self) -> None:
        self.stdout = io.StringIO()
        self._returncode: int | None = None
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:
        self._returncode = 9
        return self._returncode

    def kill(self) -> None:
        self.killed = True
        self._returncode = 9


class _AsciiOutput:
    encoding = "ascii"

    def __init__(self) -> None:
        self.writes: list[str] = []

    def write(self, text: str) -> int:
        self.writes.append(text)
        return len(text)


class _BrokenOutput:
    encoding = "utf-8"

    def write(self, text: str) -> int:
        raise OSError("closed stdout")


class _ClosedOutput:
    encoding = "utf-8"

    def write(self, text: str) -> int:
        raise ValueError("I/O operation on closed file")


def _create_runner_files(tmp_path: Path) -> tuple[Path, Path, Path]:
    executable = tmp_path / "JVLinkToSQLite.exe"
    executable.write_bytes(b"")
    setting = tmp_path / "setting.xml"
    setting.write_text("<setting />", encoding="utf-8")
    database = tmp_path / "race.db"
    return executable, setting, database


def _python_runner(
    tmp_path: Path, *, timeout_seconds: float | None
) -> tuple[JVLinkToSQLiteRunner, Path]:
    _, setting, database = _create_runner_files(tmp_path)
    return JVLinkToSQLiteRunner(
        Path(sys.executable), database, timeout_seconds=timeout_seconds
    ), setting


def _start_python_child(
    monkeypatch: pytest.MonkeyPatch, script: str
) -> "list[subprocess.Popen[str]]":
    """Replace the provider command with a real Python child running ``script``."""
    popen = subprocess.Popen
    started: list[subprocess.Popen[str]] = []

    def start(_command: list[str], **kwargs: Any) -> object:
        process = popen([sys.executable, "-u", "-c", script], **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(f"{_RUNNER}.subprocess.Popen", start)
    return started


@contextmanager
def _grandchild_script(tmp_path: Path, *, output: str, child_waits: bool) -> Iterator[str]:
    """Yield a child script whose own child inherits the output pipe and keeps it open.

    The grandchild ends by itself when the stop file appears (or after 60 seconds), so the
    test never signals a process id.
    """
    stop = tmp_path / "stop-grandchild"
    grandchild = (
        "import pathlib, time\n"
        "limit = time.monotonic() + 60\n"
        f"while time.monotonic() < limit and not pathlib.Path({str(stop)!r}).exists():\n"
        "    time.sleep(0.05)\n"
    )
    try:
        yield (
            "import subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-c', {grandchild!r}],\n"
            "                 stdout=sys.stdout, stderr=sys.stdout)\n"
            f"print({output!r}, flush=True)\n" + ("time.sleep(60)\n" if child_waits else "")
        )
    finally:
        stop.touch()


@pytest.mark.parametrize(
    ("skip_last_modified_update", "expected_suffix"),
    [
        (False, []),
        (True, ["--skipslastmodifiedupdate"]),
    ],
)
def test_execute_invokes_exec_mode_without_shell(
    tmp_path: Path,
    skip_last_modified_update: bool,
    expected_suffix: list[str],
) -> None:
    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)
    process = _CompletedProcess("", 0)

    with patch(
        "jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen", return_value=process
    ) as popen:
        runner.execute(setting, skip_last_modified_update=skip_last_modified_update)

    popen.assert_called_once_with(
        [
            str(executable.resolve()),
            "main",
            "--mode",
            "Exec",
            "--datasource",
            str(database.resolve()),
            "--setting",
            str(setting.resolve()),
            *expected_suffix,
        ],
        cwd=executable.resolve().parent,
        encoding="cp932",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        shell=False,
        text=True,
        bufsize=1,
    )


def test_execute_parses_data_spec_api_returncodes(tmp_path: Path) -> None:
    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)
    output = "[INFO] [JVOpen] RC=-1 (0B41, 2008012701010801)\n"

    with patch(
        "jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen",
        return_value=_CompletedProcess(output, 0),
    ):
        result = runner.execute(setting)

    assert result == JVLinkExecutionResult(
        {"0B41": -1},
        frozenset({"0B41"}),
        api_results={"0B41": ("JVOpen", -1)},
        open_returncodes={"0B41": -1},
        process_returncode=0,
    )


def test_execute_streams_provider_output_on_non_interactive_console(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)
    output = "[INFO] [JVOpen] RC=-1 (0B41, 2008012701010801)\n"

    with patch(
        "jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen",
        return_value=_CompletedProcess(output, 0),
    ):
        result = runner.execute(setting)

    assert result.no_data_specs == frozenset({"0B41"})
    assert "JVOpen" in capsys.readouterr().out


def test_execute_does_not_treat_jvread_minus_one_as_no_data(tmp_path: Path) -> None:
    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)
    output = "[INFO] [JVRead] RC=-1 (0B41, 2008012701010801)\n"

    with patch(
        "jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen",
        return_value=_CompletedProcess(output, 0),
    ):
        result = runner.execute(setting)

    assert result == JVLinkExecutionResult(
        {"0B41": -1}, api_results={"0B41": ("JVRead", -1)}, process_returncode=0
    )


@pytest.mark.parametrize(
    ("line", "errors"),
    [
        ("[JVInit]sid が設定されていない。RC=-101", {"JVInit": -101}),
        ("[JVOpen]認証エラー。RC=-301", {"JVOpen": -301}),
        ("[JVInit]正常。RC=0", {}),
        ("[JVOpen]該当データ無し。RC=-1", {}),
        ("[JVRead]ファイルダウンロード中。RC=-3", {}),
        ("[JVOpen] RC=-504 (0B41, 2008012701010801)", {}),
    ],
)
def test_execute_reports_errors_that_name_no_data_spec(
    tmp_path: Path, line: str, errors: dict[str, int]
) -> None:
    executable, setting, database = _create_runner_files(tmp_path)

    with patch(
        "jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen",
        return_value=_CompletedProcess(f"[INFO] {line}\n", 0),
    ):
        result = JVLinkToSQLiteRunner(executable, database).execute(setting)

    assert result.other_errors == errors


def test_execute_marks_jvopen_error_as_fatal(tmp_path: Path) -> None:
    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)
    output = "[INFO] [JVOpen] RC=-504 (0B41, 2008012701010801)\n"

    with patch(
        "jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen",
        return_value=_CompletedProcess(output, 0),
    ):
        result = runner.execute(setting)

    assert result == JVLinkExecutionResult(
        {"0B41": -504},
        fatal_specs=frozenset({"0B41"}),
        api_results={"0B41": ("JVOpen", -504)},
        open_returncodes={"0B41": -504},
        fatal_returncodes={"0B41": -504},
        process_returncode=0,
    )


def test_execute_uses_last_api_result_for_classification(tmp_path: Path) -> None:
    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)
    output = (
        "[INFO] [JVOpen] RC=-1 (0B41, 2008012701010801)\n"
        "[INFO] [JVOpen] RC=0 (0B41, 2008012701010801)\n"
    )

    with patch(
        "jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen",
        return_value=_CompletedProcess(output, 0),
    ):
        result = runner.execute(setting)

    assert result.no_data_specs == frozenset()
    assert result.fatal_specs == frozenset()
    assert result.open_returncodes == {"0B41": 0}


def test_execute_translates_nonzero_exit_status(tmp_path: Path) -> None:
    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)
    output = "[JVOpen] RC=-504 (0B41, 2008012701010801)"

    with (
        patch(
            "jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen",
            return_value=_CompletedProcess(output, 7),
        ),
        pytest.raises(JVLinkToSQLiteError, match="status 7") as exc_info,
    ):
        runner.execute(setting)

    assert exc_info.value.returncode == 7
    assert exc_info.value.api_returncodes == {"0B41": -504}


def test_execute_translates_timeout(tmp_path: Path) -> None:
    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database, timeout_seconds=30.0)
    process = _RunningProcess()

    with (
        patch(f"{_RUNNER}.subprocess.Popen", return_value=process),
        patch(f"{_RUNNER}.time.monotonic", side_effect=itertools.count(0.0, 30.0)),
        pytest.raises(JVLinkToSQLiteError, match=r"timed out after 30\.0 seconds"),
    ):
        runner.execute(setting)

    assert process.killed


def test_execute_keeps_api_evidence_on_process_failure(tmp_path: Path) -> None:
    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)
    output = "[JVRTOpen] RC=-504 (0B41, 2008012701010801)\n"

    with (
        patch(
            "jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen",
            return_value=_CompletedProcess(output, 7),
        ),
        pytest.raises(JVLinkToSQLiteError, match="status 7") as exc_info,
    ):
        runner.execute(setting)

    assert exc_info.value.returncode == 7
    assert exc_info.value.api_results == {"0B41": ("JVRTOpen", -504)}
    assert exc_info.value.api_returncodes == {"0B41": -504}
    assert exc_info.value.fatal_returncodes == {"0B41": -504}


def test_missing_setting_is_rejected_before_process_start(tmp_path: Path) -> None:
    executable, _, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)
    missing_setting = tmp_path / "missing.xml"

    with (
        patch("jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen") as popen,
        pytest.raises(FileNotFoundError, match="setting file does not exist"),
    ):
        runner.execute(missing_setting)

    popen.assert_not_called()


def test_missing_executable_is_rejected(tmp_path: Path) -> None:
    database = tmp_path / "race.db"

    with pytest.raises(FileNotFoundError, match="executable does not exist"):
        JVLinkToSQLiteRunner(tmp_path / "missing.exe", database)


def test_database_parent_must_exist(tmp_path: Path) -> None:
    executable = tmp_path / "JVLinkToSQLite.exe"
    executable.write_bytes(b"")

    with pytest.raises(FileNotFoundError, match="database parent directory does not exist"):
        JVLinkToSQLiteRunner(executable, tmp_path / "missing" / "race.db")


@pytest.mark.parametrize("timeout_seconds", [0.0, -1.0])
def test_timeout_must_be_positive(tmp_path: Path, timeout_seconds: float) -> None:
    executable, _, database = _create_runner_files(tmp_path)

    with pytest.raises(ValueError, match="timeout_seconds must be positive"):
        JVLinkToSQLiteRunner(executable, database, timeout_seconds=timeout_seconds)


def test_assert_not_running_uses_process_inspection(tmp_path: Path) -> None:
    executable, _, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)

    with patch(
        "jra_van_retriever.acquisition.jvlink_runner.process_with_image_name_exists",
        return_value=False,
    ) as exists:
        runner.assert_not_running()

    exists.assert_called_once_with("JVLinkToSQLite.exe")


def test_assert_not_running_rejects_matching_process(tmp_path: Path) -> None:
    executable, _, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)

    with (
        patch(
            "jra_van_retriever.acquisition.jvlink_runner.process_with_image_name_exists",
            return_value=True,
        ),
        pytest.raises(JVLinkToSQLiteError, match="still running"),
    ):
        runner.assert_not_running()


def test_assert_not_running_fails_closed_when_the_state_is_unknown(tmp_path: Path) -> None:
    executable, _, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database)

    with (
        patch(
            f"{_RUNNER}.process_with_image_name_exists",
            side_effect=ProcessInspectionError("tasklist failed"),
        ),
        pytest.raises(JVLinkToSQLiteError, match="tasklist failed"),
    ):
        runner.assert_not_running()


def test_timeout_returns_with_api_evidence_while_a_grandchild_holds_the_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runner, setting = _python_runner(tmp_path, timeout_seconds=3.0)
    output = "[JVOpen] RC=-211 (0B41, 2008012701010801)"
    assert not sys.stdout.isatty()

    with _grandchild_script(tmp_path, output=output, child_waits=True) as script:
        started = _start_python_child(monkeypatch, script)
        started_at = time.monotonic()
        with pytest.raises(JVLinkToSQLiteError, match=r"timed out after 3\.0 seconds") as error:
            runner.execute(setting)
        elapsed = time.monotonic() - started_at

    assert elapsed < 3.0 + 15.0
    assert error.value.api_results == {"0B41": ("JVOpen", -211)}
    assert started[0].poll() is not None
    assert output in capsys.readouterr().out


@pytest.mark.parametrize("closes_early", [False, True])
def test_a_closed_pipe_ends_the_run_without_the_idle_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, closes_early: bool
) -> None:
    runner, setting = _python_runner(tmp_path, timeout_seconds=None)
    monkeypatch.setattr(f"{_RUNNER}._EXITED_OUTPUT_IDLE_SECONDS", 60.0)
    monkeypatch.setattr(f"{_RUNNER}._EXITED_OUTPUT_LIMIT_SECONDS", 60.0)
    script = (
        "import os, time\n"
        "print('[JVOpen] RC=-1 (0B41, 2008012701010801)', flush=True)\n"
        + ("os.close(1); os.close(2); time.sleep(1)\n" if closes_early else "")
        + "os._exit(0)\n"
    )
    _start_python_child(monkeypatch, script)

    started_at = time.monotonic()
    result = runner.execute(setting)

    assert time.monotonic() - started_at < 30.0
    assert result.api_returncodes == {"0B41": -1}


def test_normal_exit_returns_while_a_grandchild_holds_the_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, setting = _python_runner(tmp_path, timeout_seconds=None)
    monkeypatch.setattr(f"{_RUNNER}._EXITED_OUTPUT_IDLE_SECONDS", 0.5)
    output = "[JVOpen] RC=-1 (0B41, 2008012701010801)"

    with _grandchild_script(tmp_path, output=output, child_waits=False) as script:
        _start_python_child(monkeypatch, script)
        started_at = time.monotonic()
        result = runner.execute(setting)
        elapsed = time.monotonic() - started_at

    assert elapsed < 15.0
    assert result.no_data_specs == frozenset({"0B41"})


def test_a_slow_console_does_not_lose_the_last_return_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, setting = _python_runner(tmp_path, timeout_seconds=None)
    # The console needs longer than the limit for the lines left after the child ended.
    monkeypatch.setattr(f"{_RUNNER}._EXITED_OUTPUT_LIMIT_SECONDS", 0.5)
    echoed: list[str] = []

    def slow_echo(line: str) -> None:
        time.sleep(0.005)
        echoed.append(line)

    monkeypatch.setattr(f"{_RUNNER}._echo_output", slow_echo)
    _start_python_child(
        monkeypatch,
        "for index in range(300):\n"
        "    print(f'progress {index}')\n"
        "print('[JVOpen] RC=-1 (0B41, 2008012701010801)')\n"
        "print('[JVOpen] RC=-211 (0B41, 2008012701010801)')\n",
    )

    result = runner.execute(setting)

    assert result.open_returncodes == {"0B41": -211}
    assert len(echoed) == 302


def test_characters_the_console_cannot_show_are_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, setting = _python_runner(tmp_path, timeout_seconds=None)
    console = _AsciiOutput()
    monkeypatch.setattr(sys, "stdout", console)
    line = "[JVOpen] RC=-1 (0B41, 2008012701010801) \u99ac\n"
    _start_python_child(
        monkeypatch, f"import sys; sys.stdout.buffer.write({line!r}.encode('cp932'))"
    )

    result = runner.execute(setting)

    assert result.api_returncodes == {"0B41": -1}
    assert "2008012701010801) ?" in "".join(console.writes)


@pytest.mark.parametrize("console", [None, _BrokenOutput(), _ClosedOutput()])
def test_console_failures_do_not_change_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, console: object
) -> None:
    runner, setting = _python_runner(tmp_path, timeout_seconds=None)
    monkeypatch.setattr(sys, "stdout", console)
    _start_python_child(monkeypatch, "print('[JVOpen] RC=-1 (0B41, 2008012701010801)')")

    assert runner.execute(setting).api_returncodes == {"0B41": -1}


def test_an_interrupted_run_leaves_no_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, setting = _python_runner(tmp_path, timeout_seconds=None)

    def interrupt(_line: str) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(f"{_RUNNER}._echo_output", interrupt)
    started = _start_python_child(monkeypatch, "import time; print('started'); time.sleep(60)")

    with pytest.raises(KeyboardInterrupt):
        runner.execute(setting)

    assert started[0].poll() is not None


def test_an_unconfirmed_end_is_reported_as_its_own_error(tmp_path: Path) -> None:
    class Unkillable(_RunningProcess):
        def poll(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            raise subprocess.TimeoutExpired("JVLinkToSQLite", timeout or 0.0)

    executable, setting, database = _create_runner_files(tmp_path)
    runner = JVLinkToSQLiteRunner(executable, database, timeout_seconds=0.2)
    process = Unkillable()
    process.stdout = io.StringIO("[JVOpen] RC=-303 (0B41, 2008012701010801)\n")

    with (
        patch(f"{_RUNNER}.subprocess.Popen", return_value=process),
        pytest.raises(JVLinkToSQLiteTerminationError, match="cannot confirm") as error,
    ):
        runner.execute(setting)

    assert process.killed
    assert error.value.api_returncodes == {"0B41": -303}
