"""Run the local JVLinkToSQLite executable for race-data acquisition."""

from __future__ import annotations

import queue
import re
import subprocess
import sys
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from jra_van_retriever.acquisition.windows_process import (
    ProcessInspectionError,
    process_with_image_name_exists,
)


@dataclass(frozen=True)
class JVLinkExecutionResult:
    """Return values reported by JV-Link for each requested DataSpec."""

    api_returncodes: dict[str, int]
    no_data_specs: frozenset[str] = frozenset()
    fatal_specs: frozenset[str] = frozenset()
    api_results: dict[str, tuple[str, int]] = field(default_factory=dict)
    open_returncodes: dict[str, int] = field(default_factory=dict)
    fatal_returncodes: dict[str, int] = field(default_factory=dict)
    process_returncode: int | None = None
    # Errors that name no DataSpec, by API; for example JVInit.
    other_errors: dict[str, int] = field(default_factory=dict)


class JVLinkToSQLiteError(RuntimeError):
    """Report a failure while invoking JVLinkToSQLite."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        api_returncodes: dict[str, int] | None = None,
        fatal_returncodes: dict[str, int] | None = None,
        api_results: dict[str, tuple[str, int]] | None = None,
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.api_returncodes = api_returncodes or {}
        self.fatal_returncodes = fatal_returncodes or {}
        self.api_results = api_results or {}


class JVLinkToSQLiteTerminationError(JVLinkToSQLiteError):
    """Report that a failed run's JVLinkToSQLite process may still be running."""


_API_RETURNCODE = re.compile(
    r"\[(?P<api>JVOpen|JVRTOpen|JVStatus|JVRead|JVGets)\][^\r\n]*?"
    r"RC=(?P<code>-?\d+)\s*\((?P<data_spec>[0-9A-Z]{4})\s*,"
)
_API_ERROR = re.compile(r"\[(?P<api>JV[A-Za-z]+)\][^\r\n]*?RC=(?P<code>-\d+)")

_OUTPUT_POLL_SECONDS = 0.1
_CHILD_EXIT_WAIT_SECONDS = 10.0
# Another process may keep the output pipe open after JVLinkToSQLite has ended, so the end
# of the output is the end of the pipe or an idle period, never later than the limit.
_EXITED_OUTPUT_IDLE_SECONDS = 5.0
_EXITED_OUTPUT_LIMIT_SECONDS = 10.0
_KILLED_OUTPUT_IDLE_SECONDS = 1.0
_KILLED_OUTPUT_LIMIT_SECONDS = 4.0


class _ExecutionTimedOut(Exception):
    """Signal that the configured execution deadline elapsed."""


@dataclass(frozen=True)
class _ParsedApiResults:
    latest: dict[str, tuple[str, int]]
    open_returncodes: dict[str, int]
    fatal_returncodes: dict[str, int]
    no_data_specs: frozenset[str]
    fatal_specs: frozenset[str]
    other_errors: dict[str, int]


def _is_error(api: str, code: int) -> bool:
    """Return whether JV-Link reports a failure, not "no data" or a normal read state."""
    if api in {"JVRead", "JVGets"} and code in {-1, -3}:
        return False
    return code < 0 and not (api in {"JVOpen", "JVRTOpen"} and code == -1)


def _parse_api_returncodes(output: str) -> _ParsedApiResults:
    """Extract API return codes and their terminal classifications."""
    latest: dict[str, tuple[str, int]] = {}
    open_returncodes: dict[str, int] = {}
    named: set[int] = set()
    for match in _API_RETURNCODE.finditer(output):
        named.add(match.start())
        data_spec = match.group("data_spec")
        api = match.group("api")
        code = int(match.group("code"))
        latest[data_spec] = (api, code)
        if api in {"JVOpen", "JVRTOpen"}:
            open_returncodes[data_spec] = code
    no_data_specs = {
        spec for spec, (api, code) in latest.items() if api in {"JVOpen", "JVRTOpen"} and code == -1
    }
    fatal_returncodes = {spec: code for spec, (api, code) in latest.items() if _is_error(api, code)}
    other_errors = {
        match.group("api"): int(match.group("code"))
        for match in _API_ERROR.finditer(output)
        if match.start() not in named and _is_error(match.group("api"), int(match.group("code")))
    }
    return _ParsedApiResults(
        latest,
        open_returncodes,
        fatal_returncodes,
        frozenset(no_data_specs),
        frozenset(fatal_returncodes),
        other_errors,
    )


def _echo_output(line: str) -> None:
    """Show one line of the executable's output; a failure never affects the run."""
    stream = sys.stdout
    if stream is None:
        return
    encoding = getattr(stream, "encoding", None) or "utf-8"
    # UnicodeError is a ValueError, as is writing to a closed stream.
    with suppress(OSError, ValueError):
        text = line.encode(encoding, errors="replace").decode(encoding)
        print(text, end="" if text.endswith(("\n", "\r")) else "\n", file=stream)


def _execution_result(output: str, returncode: int) -> JVLinkExecutionResult:
    parsed = _parse_api_returncodes(output)
    return JVLinkExecutionResult(
        {spec: code for spec, (_, code) in parsed.latest.items()},
        parsed.no_data_specs,
        parsed.fatal_specs,
        parsed.latest,
        parsed.open_returncodes,
        parsed.fatal_returncodes,
        returncode,
        parsed.other_errors,
    )


def _execution_error(
    message: str,
    output: str,
    *,
    returncode: int | None = None,
    error_type: type[JVLinkToSQLiteError] = JVLinkToSQLiteError,
) -> JVLinkToSQLiteError:
    parsed = _parse_api_returncodes(output)
    return error_type(
        message,
        returncode=returncode,
        api_returncodes={spec: code for spec, (_, code) in parsed.latest.items()},
        fatal_returncodes=parsed.fatal_returncodes,
        api_results=parsed.latest,
    )


class JVLinkToSQLiteRunner:
    """Represent one configured local JVLinkToSQLite process boundary."""

    def __init__(
        self,
        executable: Path,
        database: Path,
        *,
        timeout_seconds: float | None = None,
        validate_executable: bool = True,
    ) -> None:
        """Configure the executable and SQLite destination used by each run.

        Args:
            executable: Path to the local JVLinkToSQLite executable.
            database: SQLite database path passed to JVLinkToSQLite. The file may
                already exist or be created by JVLinkToSQLite, but its parent
                directory must exist.
            timeout_seconds: Optional positive process timeout. ``None`` allows
                JVLinkToSQLite to run until it exits.

        Raises:
            FileNotFoundError: If the executable or database parent directory
                does not exist.
            ValueError: If the executable is not a file, the database path names
                an existing non-file, or the timeout is not positive.
        """
        self._executable = (
            _resolve_existing_file(executable, "JVLinkToSQLite executable")
            if validate_executable
            else executable.expanduser().resolve()
        )
        self._database = database.expanduser().resolve()
        if not self._database.parent.is_dir():
            raise FileNotFoundError(
                f"database parent directory does not exist: {self._database.parent}"
            )
        if self._database.exists() and not self._database.is_file():
            raise ValueError(f"database path is not a file: {self._database}")
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._timeout_seconds = timeout_seconds

    def execute(
        self, setting: Path, *, skip_last_modified_update: bool = False
    ) -> JVLinkExecutionResult:
        """Run JVLinkToSQLite once in ``Exec`` mode.

        The setting and database paths are passed as argv tokens without a shell.
        JVLinkToSQLite may update its setting file after a successful run unless
        ``skip_last_modified_update`` is true.

        Args:
            setting: Existing JVLinkToSQLite XML setting file.
            skip_last_modified_update: Pass the JVLinkToSQLite option that keeps
                the latest read-start position unchanged.

        Raises:
            FileNotFoundError: If the setting file does not exist.
            ValueError: If the setting path is not a file.
            JVLinkToSQLiteError: If the process cannot start, times out, or exits
                with a non-zero status. Any DataSpec-specific JV-Link return
                codes observed before the failure are attached to the exception.
            JVLinkToSQLiteTerminationError: If the run failed or was interrupted and
                the end of the killed process could not be confirmed.
        """
        setting_path = _resolve_existing_file(setting, "JVLinkToSQLite setting file")
        command = [
            str(self._executable),
            "main",
            "--mode",
            "Exec",
            "--datasource",
            str(self._database),
            "--setting",
            str(setting_path),
        ]
        if skip_last_modified_update:
            command.append("--skipslastmodifiedupdate")

        return self._execute_streaming(command)

    def _execute_streaming(self, command: list[str]) -> JVLinkExecutionResult:
        """Run the provider process while echoing each output line immediately."""
        try:
            process = subprocess.Popen(
                command,
                cwd=self._executable.parent,
                encoding="cp932",
                errors="replace",
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                shell=False,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            raise JVLinkToSQLiteError(f"failed to start JVLinkToSQLite: {exc}") from exc

        stream = process.stdout
        assert stream is not None
        events: queue.Queue[str | None] = queue.Queue()

        def read_output() -> None:
            # Only this thread touches the pipe: closing it elsewhere blocks on Windows
            # while another process holds it.
            try:
                for line in stream:
                    events.put(line)
            finally:
                events.put(None)

        output: list[str] = []
        pipe_open = True
        deadline = (
            time.monotonic() + self._timeout_seconds if self._timeout_seconds is not None else None
        )
        try:
            threading.Thread(target=read_output, daemon=True).start()
            while (returncode := process.poll()) is None:
                wait_seconds = _OUTPUT_POLL_SECONDS
                if deadline is not None:
                    wait_seconds = min(wait_seconds, deadline - time.monotonic())
                    if wait_seconds <= 0:
                        raise _ExecutionTimedOut
                try:
                    line = events.get(timeout=wait_seconds)
                except queue.Empty:
                    continue
                if line is None:
                    # The pipe usually closes just before the process is seen to end.
                    pipe_open = False
                    continue
                output.append(line)
                _echo_output(line)
        except BaseException as exc:
            # The caller releases the raw database lock next, so the child must be gone.
            ended = _terminate_child(process)
            if ended and not isinstance(exc, _ExecutionTimedOut):
                raise
            if pipe_open:
                output += _remaining_output(
                    events, _KILLED_OUTPUT_IDLE_SECONDS, _KILLED_OUTPUT_LIMIT_SECONDS
                )
            if not ended:
                raise _execution_error(
                    "cannot confirm that JVLinkToSQLite ended after it was killed",
                    "".join(output),
                    error_type=JVLinkToSQLiteTerminationError,
                ) from exc
            raise _execution_error(
                f"JVLinkToSQLite timed out after {self._timeout_seconds} seconds",
                "".join(output),
            ) from exc

        if pipe_open:
            output += _remaining_output(
                events, _EXITED_OUTPUT_IDLE_SECONDS, _EXITED_OUTPUT_LIMIT_SECONDS
            )
        combined = "".join(output)
        if returncode != 0:
            raise _execution_error(
                f"JVLinkToSQLite exited with status {returncode}",
                combined,
                returncode=returncode,
            )
        return _execution_result(combined, returncode)

    def assert_not_running(self) -> None:
        """Fail closed unless no configured JV-Link executable is still running."""
        try:
            running = process_with_image_name_exists(self._executable.name)
        except ProcessInspectionError as exc:
            raise JVLinkToSQLiteError(str(exc)) from exc
        if running:
            raise JVLinkToSQLiteError("JVLinkToSQLite is still running")


def _terminate_child(process: subprocess.Popen[str]) -> bool:
    """Kill the direct child if needed and return whether its end was confirmed."""
    if process.poll() is not None:
        return True
    with suppress(OSError):
        process.kill()
    try:
        process.wait(timeout=_CHILD_EXIT_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return True


def _remaining_output(
    events: queue.Queue[str | None], idle_seconds: float, limit_seconds: float
) -> list[str]:
    """Collect, then echo, the lines left after the child ended.

    Echoing only after the collection keeps a slow console from using up the limit.
    """
    lines: list[str] = []
    stop_at = time.monotonic() + limit_seconds
    while (remaining := stop_at - time.monotonic()) > 0:
        try:
            line = events.get(timeout=min(idle_seconds, remaining))
        except queue.Empty:
            break
        if line is None:
            break
        lines.append(line)
    for line in lines:
        _echo_output(line)
    return lines


def _resolve_existing_file(path: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"{label} does not exist: {resolved}")
    if not resolved.is_file():
        raise ValueError(f"{label} is not a file: {resolved}")
    return resolved
