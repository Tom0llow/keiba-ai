"""Encrypt data with Windows DPAPI and limit who may read a file.

The key belongs to the machine, not to the signed-in user: the race-day task runs without a
sign-in (S4U), where user keys are not expected to work. Another PC cannot decrypt the data.
On this PC the file's access list is what keeps other users out.
"""

from __future__ import annotations

import csv
import ctypes
import os
import subprocess
import sys
from pathlib import Path

from purchasing.credentials import CredentialsError

_UI_FORBIDDEN = 0x1
_LOCAL_MACHINE = 0x4
_SYSTEM_SID = "S-1-5-18"
_ADMINISTRATORS_SID = "S-1-5-32-544"
_TOOL_TIMEOUT_SECONDS = 10.0


class _Blob(ctypes.Structure):
    _fields_ = (("size", ctypes.c_uint32), ("data", ctypes.c_void_p))


def protect(data: bytes) -> bytes:
    """Encrypt ``data`` so that only this machine can decrypt it."""
    return _crypt("CryptProtectData", data)


def unprotect(data: bytes) -> bytes:
    """Decrypt data that ``protect`` encrypted on this machine."""
    return _crypt("CryptUnprotectData", data)


def restrict_to_current_user(path: Path) -> None:
    """Let only the current user, SYSTEM and administrators use the file.

    Raises:
        CredentialsError: If the access list cannot be set.
    """
    user = _current_user_sid()
    grants = [f"*{sid}:F" for sid in (user, _SYSTEM_SID, _ADMINISTRATORS_SID)]
    _run_tool("icacls.exe", str(path), "/inheritance:r", "/grant:r", *grants)


def _current_user_sid() -> str:
    rows = list(csv.reader(_run_tool("whoami.exe", "/user", "/fo", "csv", "/nh").splitlines()))
    if len(rows) != 1 or len(rows[0]) != 2 or not rows[0][1].startswith("S-1-"):
        raise CredentialsError("the current Windows user cannot be determined")
    return rows[0][1]


def _run_tool(name: str, *arguments: str) -> str:
    if sys.platform != "win32":
        raise CredentialsError("credentials can be stored on Windows only")
    # A full path: Git Bash puts another whoami on PATH.
    tool = Path(os.environ["SYSTEMROOT"]) / "System32" / name
    try:
        result = subprocess.run(
            [str(tool), *arguments],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=_TOOL_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CredentialsError(f"{name} failed ({type(exc).__name__})") from None
    if result.returncode != 0:
        raise CredentialsError(f"{name} failed with exit code {result.returncode}")
    return result.stdout


def _crypt(function: str, data: bytes) -> bytes:
    if sys.platform != "win32":
        raise CredentialsError("credentials can be stored on Windows only")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    call = getattr(crypt32, function)
    call.argtypes = [
        ctypes.POINTER(_Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_Blob),
    ]
    call.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    target = _Blob()
    flags = _UI_FORBIDDEN | _LOCAL_MACHINE
    if not call(ctypes.byref(source), None, None, None, None, flags, ctypes.byref(target)):
        raise CredentialsError(f"{function} failed with Windows error {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel32.LocalFree(target.data)
