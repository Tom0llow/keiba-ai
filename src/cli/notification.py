"""Send short notices to a Discord webhook without exposing its address (ADR-059).

The address contains a token. It is read from a file outside the repository, and no message,
log line or exception raised here contains it.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import Future
from http.client import HTTPMessage
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

_HOST = "discord.com"
_PATH = re.compile(r"/api/webhooks/\d+/[A-Za-z0-9_-]+")
# Discord rejects requests without a User-Agent and messages over 2,000 characters.
_USER_AGENT = "DiscordBot (local, 1.0)"
_MAX_CHARACTERS = 1900
_TOTAL_SECONDS = 15.0
_ATTEMPT_SECONDS = 5.0
_RETRY_SECONDS = 1.0
_SUCCESS = frozenset({200, 204})


class NotificationSettingError(ValueError):
    """Report an unusable webhook address without showing it."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turn a redirect into an error: following it would drop the message."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> None:
        return None


class DiscordNotifier:
    """Send each notice in the background and report whether Discord accepted it."""

    def __init__(self, webhook_url_file: Path) -> None:
        self._webhook_url_file = webhook_url_file

    def send(self, text: str) -> Future[bool]:
        """Start sending one notice; the result is False when it was not accepted."""
        future: Future[bool] = Future()

        def work() -> None:
            try:
                future.set_result(send_webhook(read_webhook_url(self._webhook_url_file), text))
            except Exception as exc:
                # The answer comes first: a failed print must not leave the notice open.
                future.set_result(False)
                # Only this module's own error text is known to be free of the address.
                reason = exc if isinstance(exc, NotificationSettingError) else type(exc).__name__
                print(f"notice not sent: {reason}", file=sys.stderr)

        # A daemon thread never keeps the process alive after the last capture.
        threading.Thread(target=work, daemon=True).start()
        return future


def read_webhook_url(path: Path) -> str:
    """Read and check the webhook address."""
    try:
        url = path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise NotificationSettingError(
            f"the webhook address file cannot be read ({type(exc).__name__})"
        ) from None
    try:
        parts = urlsplit(url)
    except ValueError:
        raise NotificationSettingError("the webhook address is not a URL") from None
    if (
        parts.scheme != "https"
        or parts.netloc != _HOST
        or _PATH.fullmatch(parts.path) is None
        or parts.query
        or parts.fragment
    ):
        raise NotificationSettingError(
            f"the webhook address must be https://{_HOST}/api/webhooks/<id>/<token>"
        )
    return url


def send_webhook(url: str, text: str, *, total_seconds: float = _TOTAL_SECONDS) -> bool:
    """Post one message, retrying temporary failures within the total time."""
    request = urllib.request.Request(
        url,
        data=json.dumps(
            {"content": text[:_MAX_CHARACTERS], "allowed_mentions": {"parse": []}},
            ensure_ascii=False,
        ).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": _USER_AGENT},
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirect)
    deadline = time.monotonic() + total_seconds
    while (remaining := deadline - time.monotonic()) > 0:
        wait = _RETRY_SECONDS
        try:
            with opener.open(request, timeout=min(_ATTEMPT_SECONDS, remaining)) as response:
                if response.status in _SUCCESS:
                    return True
                failure = f"HTTP {response.status}"
                retry = False
        except urllib.error.HTTPError as exc:
            with exc:
                failure = f"HTTP {exc.code}"
                retry = exc.code == 429 or exc.code >= 500
                if exc.code == 429:
                    wait = _retry_after(exc.headers.get("Retry-After"))
        except OSError as exc:
            failure, retry = type(exc).__name__, True
        print(f"notice attempt failed: {failure}", file=sys.stderr)
        if not retry or time.monotonic() + wait >= deadline:
            return False
        time.sleep(wait)
    return False


def _retry_after(value: str | None) -> float:
    try:
        return max(_RETRY_SECONDS, float(value or ""))
    except ValueError:
        return _RETRY_SECONDS
