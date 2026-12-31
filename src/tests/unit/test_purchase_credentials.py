"""Tests for the stored voting-site credentials, with made-up numbers only."""

import json
import subprocess
import sys
import traceback
from pathlib import Path

import pytest

from purchasing.credentials import (
    CredentialsError,
    IpatCredentials,
    check_credential,
    load_credentials,
    save_credentials,
)

NUMBERS = {
    "inet_id": "ZX81QW90",
    "member_number": "73519264",
    "pin": "8642",
    "p_ars_number": "9753",
}
CREDENTIALS = IpatCredentials(**NUMBERS)


def _full_width(text: str) -> str:
    return "".join(chr(ord(character) + 0xFEE0) for character in text)


def _flip(data: bytes) -> bytes:
    """Stand in for encryption: reversible, and the plain text is not readable."""
    return bytes(value ^ 0x5A for value in data)


def _save(path: Path) -> None:
    save_credentials(path, CREDENTIALS, protect=_flip, restrict=lambda _: None)


def _assert_hidden(text: str) -> None:
    assert not [value for value in NUMBERS.values() if value in text]


def test_saved_credentials_are_read_back_and_not_stored_in_plain_text(tmp_path: Path) -> None:
    path = tmp_path / "new" / "credentials"

    _save(path)

    assert load_credentials(path, unprotect=_flip) == CREDENTIALS
    _assert_hidden(path.read_bytes().decode("latin-1"))
    assert [item.name for item in path.parent.iterdir()] == ["credentials"]


def test_representations_hide_the_numbers() -> None:
    for text in (repr(CREDENTIALS), str(CREDENTIALS), f"{CREDENTIALS}", repr([CREDENTIALS])):
        _assert_hidden(text)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("inet_id", "ZX81QW9"),
        ("inet_id", "ZX81QW901"),
        ("inet_id", "ZX81QWI0"),
        ("inet_id", "ZX81QWO0"),
        ("inet_id", _full_width("ZX81QW90")),
        ("member_number", "7351926"),
        ("member_number", "73519264\n"),
        ("member_number", _full_width("73519264")),
        ("pin", "864"),
        ("pin", "86429"),
        ("pin", 8642),
        ("p_ars_number", "97a3"),
        ("p_ars_number", ""),
    ],
)
def test_a_wrong_form_is_rejected_without_showing_the_value(name: str, value: object) -> None:
    with pytest.raises(CredentialsError, match=name) as caught:
        check_credential(name, value)

    if value:
        assert str(value) not in str(caught.value)


def test_the_file_is_restricted_while_it_is_still_empty(tmp_path: Path) -> None:
    seen: list[int] = []

    save_credentials(
        tmp_path / "credentials",
        CREDENTIALS,
        protect=_flip,
        restrict=lambda path: seen.append(path.stat().st_size),
    )

    assert seen == [0]


def test_a_failed_restriction_keeps_the_earlier_file_and_leaves_nothing_else(
    tmp_path: Path,
) -> None:
    path = tmp_path / "credentials"
    _save(path)
    earlier = path.read_bytes()

    def refuse(_: Path) -> None:
        raise CredentialsError("no access list")

    with pytest.raises(CredentialsError, match="no access list"):
        save_credentials(path, CREDENTIALS, protect=lambda data: data, restrict=refuse)

    assert path.read_bytes() == earlier
    assert [item.name for item in tmp_path.iterdir()] == ["credentials"]


@pytest.mark.parametrize("marker_is_file", [True, False])
def test_a_place_inside_a_repository_or_worktree_is_refused(
    tmp_path: Path, marker_is_file: bool
) -> None:
    marker = tmp_path / ".git"
    marker.touch() if marker_is_file else marker.mkdir()

    with pytest.raises(CredentialsError, match="outside a Git repository"):
        _save(tmp_path / "data" / "credentials")

    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json " + NUMBERS["member_number"].encode(),
        json.dumps(NUMBERS).encode(),
        json.dumps({**NUMBERS, "format": "ipat_credentials", "format_version": 2}).encode(),
        json.dumps(
            {**NUMBERS, "format": "ipat_credentials", "format_version": 1, "pin": "86"}
        ).encode(),
        b"\xff\xfe",
    ],
)
def test_unknown_content_is_rejected_without_showing_it(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "credentials"
    path.write_bytes(_flip(content))

    with pytest.raises(CredentialsError) as caught:
        load_credentials(path, unprotect=_flip)

    _assert_hidden("".join(traceback.format_exception(caught.value)))


def test_a_missing_file_names_the_command_that_creates_it(tmp_path: Path) -> None:
    with pytest.raises(CredentialsError, match="register-credentials"):
        load_credentials(tmp_path / "none", unprotect=_flip)


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI and access lists exist on Windows only")
def test_windows_encryption_and_access_list_work_for_real(tmp_path: Path) -> None:
    from purchasing.windows_secret import protect, restrict_to_current_user, unprotect

    path = tmp_path / "credentials"
    save_credentials(path, CREDENTIALS, protect=protect, restrict=restrict_to_current_user)

    assert load_credentials(path, unprotect=unprotect) == CREDENTIALS
    data = path.read_bytes()
    _assert_hidden(data.decode("latin-1") + data.decode("utf-16-le", "replace"))
    # /findsid would need names; the count shows that nothing was inherited.
    listing = subprocess.run(
        ["icacls.exe", str(path)], capture_output=True, text=True, errors="replace", check=True
    ).stdout
    assert listing.count(":(F)") == 3
    assert "(I)" not in listing
    broken = data[:-1] + bytes([data[-1] ^ 1])
    path.write_bytes(broken)
    with pytest.raises(CredentialsError, match="CryptUnprotectData"):
        load_credentials(path, unprotect=unprotect)


@pytest.mark.skipif(sys.platform == "win32", reason="the refusal concerns other systems")
def test_other_systems_are_refused() -> None:
    from purchasing.windows_secret import protect

    with pytest.raises(CredentialsError, match="Windows only"):
        protect(b"data")
