"""Inspect local Windows processes by image name."""

from __future__ import annotations

import csv
import os
import subprocess

_TASKLIST_TIMEOUT_SECONDS = 10.0


class ProcessInspectionError(RuntimeError):
    """Report that the running processes could not be determined."""


def process_with_image_name_exists(image_name: str) -> bool:
    """Return whether any session runs a process with this image name.

    Raises:
        ProcessInspectionError: If ``tasklist`` cannot answer, so that callers never
            mistake an unknown state for a stopped process.
    """
    if os.name != "nt":
        raise ProcessInspectionError(f"cannot verify {image_name} process on this platform")
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            # The "no tasks" message is localized; only the ASCII image name matters.
            errors="replace",
            check=False,
            shell=False,
            timeout=_TASKLIST_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProcessInspectionError(f"failed to inspect {image_name} process: {exc}") from exc
    if result.returncode != 0:
        raise ProcessInspectionError(
            f"tasklist failed while inspecting {image_name}: {result.returncode}"
        )
    expected = image_name.casefold()
    return any(
        row and row[0].strip().casefold() == expected
        for row in csv.reader(result.stdout.splitlines())
    )
