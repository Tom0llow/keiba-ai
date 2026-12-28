"""Tests for the scheduled task definition of the automatic race-day run."""

import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from typer.testing import CliRunner

from main import app

_SCRIPTS = Path(__file__).parents[3] / "scripts" / "race-day"
_NAMESPACE = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def _text(task: ET.Element, path: str) -> str | None:
    return task.findtext("/".join(f"t:{part}" for part in path.split("/")), None, _NAMESPACE)


def test_the_task_starts_the_registered_command_every_five_minutes() -> None:
    template = (_SCRIPTS / "race-day-run.xml").read_text(encoding="utf-8")
    task = ET.fromstring(template)

    assert set(re.findall(r"\{\{(\w+)\}\}", template)) == {
        "USER_ID",
        "LOGON_TYPE",
        "PYTHON",
        "ROOT",
    }
    triggers = task.find("t:Triggers", _NAMESPACE)
    assert triggers is not None
    assert [trigger.tag.split("}")[1] for trigger in triggers] == ["CalendarTrigger", "BootTrigger"]
    for trigger in triggers:
        assert _text(trigger, "Repetition/Interval") == "PT5M"
        assert _text(trigger, "Repetition/Duration") == "PT13H"
        # The default, true, would end a running day when the window closes.
        assert _text(trigger, "Repetition/StopAtDurationEnd") == "false"
    assert (_text(triggers[0], "StartBoundary") or "").endswith("T06:00:00")
    assert _text(triggers[0], "ScheduleByDay/DaysInterval") == "1"
    assert _text(triggers[1], "Delay") == "PT1M"
    assert _text(task, "Principals/Principal/RunLevel") == "LeastPrivilege"
    assert _text(task, "Principals/Principal/LogonType") == "{{LOGON_TYPE}}"
    # The script fills this in; without S4U nothing runs before someone signs in.
    script = (_SCRIPTS / "register-task.ps1").read_text(encoding="utf-8")
    assert "[string] $LogonType = 'S4U'" in script
    assert "if ($LogonType -eq 'S4U') { 'S4U' } else { 'InteractiveToken' }" in script
    for name, value in {
        "MultipleInstancesPolicy": "IgnoreNew",
        "StartWhenAvailable": "true",
        "WakeToRun": "true",
        "ExecutionTimeLimit": "PT14H",
        "Priority": "5",
        "RunOnlyIfNetworkAvailable": "false",
        "DisallowStartIfOnBatteries": "false",
    }.items():
        assert _text(task, f"Settings/{name}") == value
    arguments = _text(task, "Actions/Exec/Arguments")
    assert arguments == r"src\main.py race-day run"
    assert _text(task, "Actions/Exec/WorkingDirectory") == "{{ROOT}}"
    assert CliRunner().invoke(app, [*arguments.split()[1:], "--help"]).exit_code == 0


@pytest.mark.skipif(sys.platform != "win32", reason="the script registers a Windows task")
@pytest.mark.parametrize(
    ("options", "logon_type"),
    [([], "S4U"), (["-LogonType", "Interactive"], "InteractiveToken")],
)
def test_print_only_shows_the_complete_definition(options: list[str], logon_type: str) -> None:
    result = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-File",
            str(_SCRIPTS / "register-task.ps1"),
            "-PrintOnly",
            *options,
        ],
        capture_output=True,
        check=True,
        encoding="utf-8",
        errors="replace",
    )

    assert "{{" not in result.stdout
    task = ET.fromstring(result.stdout)
    assert _text(task, "Principals/Principal/LogonType") == logon_type
    assert (_text(task, "Principals/Principal/UserId") or "").startswith("S-1-5-21-")
    root = Path(_text(task, "Actions/Exec/WorkingDirectory") or "")
    assert root == Path(__file__).parents[3]
    assert Path(_text(task, "Actions/Exec/Command") or "") == root / ".venv/Scripts/python.exe"
