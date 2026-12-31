"""Load the settings of the automatic purchase (ADR-065)."""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path
from urllib.parse import urlsplit

from configuration.loader import load_toml
from configuration.path_resolver import resolve_path

# The credentials are typed on this host only. The loopback address serves the tests.
_SITE_HOST = "www.ipat.jra.go.jp"
_LOOPBACK = "127.0.0.1"
# One state per PC: another directory would not know what was already sent.
_STATE_DIR = "~/.keiba-ai/purchase"
_CREDENTIALS_FILE = "~/.keiba-ai/ipat-credentials"


@dataclass(frozen=True)
class PurchaseConfig:
    """Checked settings of ``configs/purchase.toml``.

    Attributes:
        credentials_file: Encrypted sign-in numbers.
        state_dir: Journal and switches, shared by every checkout of this PC.
        site_url: First sign-in page of the voting site.
        send_lead_seconds: Time before the sales close after which nothing is sent.
        daily_limit_yen: Most yen per race day over all recorded purchases.
    """

    credentials_file: Path
    state_dir: Path
    site_url: str
    send_lead_seconds: int
    daily_limit_yen: int

    @classmethod
    def from_toml(cls, config_path: Path) -> PurchaseConfig:
        """Read the [purchase] section and reject missing, unknown or invalid settings."""
        resolved = config_path.expanduser().resolve()
        section = load_toml(resolved).get("purchase")
        if not isinstance(section, dict):
            raise ValueError("config must contain a [purchase] section")
        names = {field.name for field in fields(cls)}
        for problem, keys in (
            ("unknown", set(section) - names),
            ("missing", names - set(section)),
        ):
            if keys:
                raise ValueError(f"{problem} [purchase] settings: {', '.join(sorted(keys))}")
        site_url = _site_url(section["site_url"])
        state_dir = resolve_path(resolved, section["state_dir"], field="[purchase].state_dir")
        credentials_file = resolve_path(
            resolved, section["credentials_file"], field="[purchase].credentials_file"
        )
        if _is_real(site_url):
            if state_dir != _home(_STATE_DIR):
                raise ValueError(f"[purchase].state_dir must be {_STATE_DIR} for {_SITE_HOST}")
        elif state_dir == _home(_STATE_DIR) or credentials_file == _home(_CREDENTIALS_FILE):
            # A test site must neither receive the real numbers nor mix up the real record.
            raise ValueError(
                f"[purchase] settings for {_LOOPBACK} must not use {_STATE_DIR} "
                f"or {_CREDENTIALS_FILE}"
            )
        return cls(
            credentials_file=credentials_file,
            state_dir=state_dir,
            site_url=site_url,
            send_lead_seconds=_integer(section["send_lead_seconds"], "send_lead_seconds", 10, 120),
            daily_limit_yen=_integer(section["daily_limit_yen"], "daily_limit_yen", 0, 10_000),
        )

    @property
    def is_real_site(self) -> bool:
        """Return whether money can be spent on the configured site."""
        return _is_real(self.site_url)


def _home(path: str) -> Path:
    return Path(path).expanduser().resolve()


def _is_real(site_url: str) -> bool:
    return urlsplit(site_url).hostname != _LOOPBACK


def _site_url(value: object) -> str:
    parts = urlsplit(value) if isinstance(value, str) else None
    if parts is None or (parts.scheme, parts.hostname) not in {
        ("https", _SITE_HOST),
        ("http", _LOOPBACK),
    }:
        raise ValueError(f"[purchase].site_url must be on https://{_SITE_HOST}")
    return parts.geturl()


def _integer(value: object, name: str, lowest: int, highest: int) -> int:
    if type(value) is not int or not lowest <= value <= highest:
        raise ValueError(f"[purchase].{name} must be an integer from {lowest} to {highest}")
    return value
