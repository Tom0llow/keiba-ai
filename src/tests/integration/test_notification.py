"""Tests for webhook notices against a local HTTP server."""

import io
import json
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from cli import notification
from cli.notification import (
    DiscordNotifier,
    NotificationSettingError,
    read_webhook_url,
    send_webhook,
)

_SECRET = "aB3_secret-token"
_URL = f"https://discord.com/api/webhooks/123456/{_SECRET}"


class _Server(HTTPServer):
    answers: list[tuple[int, dict[str, str]]]
    received: list[tuple[str, dict[str, str], bytes]]
    delay_seconds: float


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received.append((self.path, dict(self.headers), body))
        time.sleep(self.server.delay_seconds)
        status, headers = self.server.answers.pop(0) if self.server.answers else (204, {})
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        self.server.received.append((self.path, dict(self.headers), b"GET"))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Server]:
    monkeypatch.setattr(notification, "_RETRY_SECONDS", 0.01)
    value = _Server(("127.0.0.1", 0), _Handler)
    value.answers, value.received, value.delay_seconds = [], [], 0.0
    thread = threading.Thread(target=value.serve_forever, daemon=True)
    thread.start()
    yield value
    value.shutdown()
    value.server_close()


def _url(server: _Server) -> str:
    return f"http://127.0.0.1:{server.server_port}/{_SECRET}"


@pytest.mark.parametrize("status", [200, 204])
def test_a_notice_is_posted_without_mentions(server: _Server, status: int) -> None:
    server.answers = [(status, {})]

    assert send_webhook(_url(server), "停止 @everyone " + "x" * 3000)

    ((_, headers, body),) = server.received
    message = json.loads(body)
    assert message["content"].startswith("停止 @everyone x")
    assert len(message["content"]) == 1900
    assert message["allowed_mentions"] == {"parse": []}
    assert headers["Content-Type"] == "application/json"
    assert not headers["User-Agent"].startswith("Python-urllib")


@pytest.mark.parametrize("status", [500, 503, 429])
def test_a_temporary_failure_is_retried(server: _Server, status: int) -> None:
    server.answers = [(status, {"Retry-After": "0"}), (204, {})]

    assert send_webhook(_url(server), "text")

    assert len(server.received) == 2


@pytest.mark.parametrize("status", [302, 400, 401, 403, 404])
def test_a_permanent_failure_is_neither_retried_nor_followed(
    server: _Server, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    server.answers = [(status, {"Location": "/elsewhere"})]

    assert not send_webhook(_url(server), "text")

    assert len(server.received) == 1
    error = capsys.readouterr().err
    assert f"HTTP {status}" in error
    assert _SECRET not in error


def test_a_long_rate_limit_is_not_waited_for(server: _Server) -> None:
    server.answers = [(429, {"Retry-After": "60"})]

    started = time.monotonic()
    assert not send_webhook(_url(server), "text", total_seconds=5.0)

    assert time.monotonic() - started < 4.0


def test_a_silent_server_ends_within_the_total_time(server: _Server) -> None:
    server.delay_seconds = 1.0

    started = time.monotonic()
    assert not send_webhook(_url(server), "text", total_seconds=0.3)

    assert time.monotonic() - started < 3.0


def test_an_unreachable_server_is_reported_without_the_address(
    server: _Server, capsys: pytest.CaptureFixture[str]
) -> None:
    url = _url(server)
    server.shutdown()
    server.server_close()

    assert not send_webhook(url, "text", total_seconds=0.5)

    assert _SECRET not in capsys.readouterr().err


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_the_address_file_may_come_from_a_windows_editor(tmp_path: Path, encoding: str) -> None:
    path = tmp_path / "webhook"
    path.write_text(f"{_URL}\r\n", encoding=encoding)

    assert read_webhook_url(path) == _URL


@pytest.mark.parametrize(
    "content",
    [
        "",
        _URL.removeprefix("https://"),
        _URL.replace("https", "http"),
        _URL.replace("discord.com", "discord.com.example"),
        _URL.replace("discord.com", "user@discord.com"),
        _URL.replace("discord.com", "discord.com:8443"),
        f"{_URL}/github",
        f"{_URL}?wait=true",
        _URL.replace("secret", "sec ret"),
        f"{_URL}\n{_URL}",
        f"https://[{_SECRET}",
    ],
)
def test_an_unusable_address_is_refused_without_showing_it(
    tmp_path: Path, content: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "webhook"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(NotificationSettingError) as error:
        read_webhook_url(path)
    assert DiscordNotifier(path).send("text").result(timeout=5) is False

    shown = f"{error.value!r} {error.value.__cause__!r} {capsys.readouterr().err}"
    assert "secret" not in shown


def test_a_missing_address_file_only_loses_the_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert DiscordNotifier(tmp_path / "missing").send("text").result(timeout=5) is False

    assert "cannot be read (FileNotFoundError)" in capsys.readouterr().err


def test_a_notice_is_answered_although_the_log_is_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FullDisk(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(threading, "excepthook", lambda _arguments: None)
    monkeypatch.setattr(sys, "stderr", FullDisk())

    assert DiscordNotifier(tmp_path / "missing").send("text").result(timeout=5) is False


def test_sending_does_not_wait_for_the_answer(
    server: _Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "webhook"
    path.write_text(_URL, encoding="utf-8")
    server.delay_seconds = 1.0
    monkeypatch.setattr(notification, "read_webhook_url", lambda _path: _url(server))

    started = time.monotonic()
    future = DiscordNotifier(path).send("text")
    assert time.monotonic() - started < 0.5

    assert future.result(timeout=10) is True
