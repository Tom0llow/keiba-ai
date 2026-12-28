"""Tests for Windows process inspection."""

import subprocess
from unittest.mock import patch

import pytest

from jra_van_retriever.acquisition.windows_process import (
    ProcessInspectionError,
    process_with_image_name_exists,
)

_MODULE = "jra_van_retriever.acquisition.windows_process"


def _completed(stdout: str, returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["tasklist"], returncode, stdout, "")


def test_inspection_uses_tasklist_csv_without_a_shell() -> None:
    with (
        patch(f"{_MODULE}.os.name", "nt"),
        patch(f"{_MODULE}.subprocess.run", return_value=_completed("")) as run,
    ):
        assert not process_with_image_name_exists("JVLinkAgent.exe")

    run.assert_called_once_with(
        ["tasklist", "/FI", "IMAGENAME eq JVLinkAgent.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
        shell=False,
        timeout=10.0,
    )


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ('"JVLINKAGENT.EXE","4240","Services","0","14,488 K"\n', True),
        ('"other.exe","1","Console","1","1 K"\n', False),
        ("情報: 指定された条件に一致するタスクは実行されていません。\n", False),
        ("INFO: No tasks are running which match the specified criteria.\n", False),
    ],
)
def test_inspection_matches_the_image_name_only(stdout: str, expected: bool) -> None:
    with (
        patch(f"{_MODULE}.os.name", "nt"),
        patch(f"{_MODULE}.subprocess.run", return_value=_completed(stdout)),
    ):
        assert process_with_image_name_exists("JVLinkAgent.exe") is expected


def test_inspection_is_refused_on_other_platforms() -> None:
    with (
        patch(f"{_MODULE}.os.name", "posix"),
        pytest.raises(ProcessInspectionError, match=r"cannot verify JVLinkAgent\.exe"),
    ):
        process_with_image_name_exists("JVLinkAgent.exe")


@pytest.mark.parametrize(
    "failure", [OSError("not found"), subprocess.TimeoutExpired(["tasklist"], 10.0)]
)
def test_inspection_failure_is_not_reported_as_stopped(failure: Exception) -> None:
    with (
        patch(f"{_MODULE}.os.name", "nt"),
        patch(f"{_MODULE}.subprocess.run", side_effect=failure),
        pytest.raises(ProcessInspectionError, match=r"failed to inspect JVLinkAgent\.exe"),
    ):
        process_with_image_name_exists("JVLinkAgent.exe")


def test_nonzero_tasklist_status_is_not_reported_as_stopped() -> None:
    with (
        patch(f"{_MODULE}.os.name", "nt"),
        patch(f"{_MODULE}.subprocess.run", return_value=_completed("", 2)),
        pytest.raises(ProcessInspectionError, match=r"tasklist failed .*: 2"),
    ):
        process_with_image_name_exists("JVLinkAgent.exe")
