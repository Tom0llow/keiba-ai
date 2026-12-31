"""Check, encrypt and read the four numbers that sign in to the JRA voting site.

No message, exception or representation made here contains a number or part of one.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Final

_FORMAT: Final = "ipat_credentials"
_FORMAT_VERSION: Final = 1
_FOUR_DIGITS: Final = (re.compile(r"[0-9]{4}"), "must be 4 half-width digits")
_RULES: Final[dict[str, tuple[re.Pattern[str], str]]] = {
    # JRA never issues the letters I and O; they are misread 1 and 0.
    "inet_id": (
        re.compile(r"[A-HJ-NP-Za-hj-np-z0-9]{8}"),
        "must be 8 half-width letters and digits without the letters I and O (use 1 and 0)",
    ),
    "member_number": (re.compile(r"[0-9]{8}"), "must be 8 half-width digits"),
    "pin": _FOUR_DIGITS,
    "p_ars_number": _FOUR_DIGITS,
}


class CredentialsError(ValueError):
    """Report unusable credentials without showing them."""


@dataclass(frozen=True, repr=False)
class IpatCredentials:
    """The numbers of one Soku-PAT member; its representation never shows them.

    Attributes:
        inet_id: INET-ID, asked first on the PC site.
        member_number: 加入者番号.
        pin: 暗証番号.
        p_ars_number: P-ARS番号.
    """

    inet_id: str
    member_number: str
    pin: str
    p_ars_number: str

    def __post_init__(self) -> None:
        for field in fields(self):
            check_credential(field.name, getattr(self, field.name))

    def __repr__(self) -> str:
        return "IpatCredentials(<hidden>)"


def check_credential(name: str, value: object) -> None:
    """Check the form of one number.

    Raises:
        CredentialsError: If the form is wrong; the message does not contain the value.
    """
    pattern, rule = _RULES[name]
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise CredentialsError(f"{name} {rule}")


def save_credentials(
    path: Path,
    credentials: IpatCredentials,
    *,
    protect: Callable[[bytes], bytes],
    restrict: Callable[[Path], None],
) -> None:
    """Encrypt the credentials and replace the file at ``path`` in one step.

    Args:
        path: Destination outside any Git repository.
        credentials: The numbers to store.
        protect: Encrypts the serialized numbers.
        restrict: Limits who may read the still empty file, before anything is written.

    Raises:
        CredentialsError: If ``path`` is a symbolic link or lies in a Git repository.
        OSError: If the file cannot be written; an earlier file is left unchanged.
    """
    if path.is_symlink():
        raise CredentialsError("the credentials file must not be a symbolic link")
    if any((parent / ".git").exists() for parent in path.absolute().parents):
        raise CredentialsError("the credentials file must be outside a Git repository")
    payload = {
        "format": _FORMAT,
        "format_version": _FORMAT_VERSION,
        **{field.name: getattr(credentials, field.name) for field in fields(credentials)},
    }
    encrypted = protect(json.dumps(payload, sort_keys=True).encode("ascii"))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "xb") as handle:
            restrict(temporary)
            handle.write(encrypted)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def load_credentials(path: Path, *, unprotect: Callable[[bytes], bytes]) -> IpatCredentials:
    """Read, decrypt and check the stored credentials.

    Raises:
        CredentialsError: If the file is missing, cannot be decrypted or has another content.
    """
    try:
        encrypted = path.read_bytes()
    except FileNotFoundError:
        raise CredentialsError(
            "no credentials are registered; run purchase register-credentials"
        ) from None
    except OSError as exc:
        raise CredentialsError(
            f"the credentials file cannot be read ({type(exc).__name__})"
        ) from None
    try:
        payload = json.loads(unprotect(encrypted))
    except CredentialsError:
        raise
    except ValueError:
        # The original error keeps the decrypted text; it must not travel further.
        raise CredentialsError("the credentials file has an unknown content") from None
    names = {field.name for field in fields(IpatCredentials)}
    if (
        not isinstance(payload, dict)
        or set(payload) != names | {"format", "format_version"}
        or payload["format"] != _FORMAT
        or payload["format_version"] != _FORMAT_VERSION
    ):
        raise CredentialsError("the credentials file has an unknown content")
    return IpatCredentials(**{name: payload[name] for name in names})
