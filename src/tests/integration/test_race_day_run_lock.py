"""Tests for the day-long race-day lock and the outputs that share the raw database."""

import io
import os
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from configuration.data_paths import DataPaths
from jra_van_retriever.acquisition.acquisition_lock import (
    AcquisitionBlocked,
    AcquisitionLock,
    RaceDayRunActive,
    RaceDayRunLock,
    progress_ledger_path,
    publication_lock,
)
from jra_van_retriever.acquisition.jvlink_runner import JVLinkExecutionResult
from jra_van_retriever.config.profiles import JVLinkConfig
from jra_van_retriever.progress.race_day_state import (
    RefreshRecord,
    read_refresh,
    read_state,
    write_refresh,
    write_state,
)
from jra_van_retriever.retriever import JraVanRetriever
from main import app

_JVLINK_CONFIG = Path("configs/jvlink.toml")


def _paths(tmp_path: Path) -> DataPaths:
    raw = tmp_path / "raw"
    raw.mkdir()
    return DataPaths(raw / "race.db", tmp_path / "processed", tmp_path / "runtime")


def _data_config(tmp_path: Path, paths: DataPaths) -> Path:
    config = tmp_path / "data.toml"
    config.write_text(
        "[paths]\n"
        f'raw_db = "{paths.raw_db.as_posix()}"\n'
        f'processed_dir = "{paths.processed_dir.as_posix()}"\n'
        f'jvlink_runtime_dir = "{paths.jvlink_runtime_dir.as_posix()}"\n',
        encoding="utf-8",
    )
    return config


def _retriever(paths: DataPaths) -> JraVanRetriever:
    """Build the real retriever without the JV-Link files of this machine."""
    seed = paths.raw_db.with_name("seed.xml")
    seed.touch()
    jvlink = replace(JVLinkConfig.from_toml(_JVLINK_CONFIG), seed_setting=seed)
    return JraVanRetriever(paths=paths, jvlink=jvlink, validate_executable=False)


def test_other_users_of_the_raw_database_are_refused_for_the_whole_run(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    ledger = progress_ledger_path(paths)

    with RaceDayRunLock(paths.raw_db):
        with pytest.raises(RaceDayRunActive), AcquisitionLock(paths.raw_db, ledger):
            pytest.fail("another mode started between captures")
        with pytest.raises(RaceDayRunActive), publication_lock(paths):
            pytest.fail("a complete output started between captures")
        with pytest.raises(RaceDayRunActive), RaceDayRunLock(paths.raw_db):
            pytest.fail("a second race-day run started")
        with AcquisitionLock(paths.raw_db, ledger, within_race_day_run=True):
            pass

    with AcquisitionLock(paths.raw_db, ledger):
        pass
    with RaceDayRunLock(paths.raw_db):
        pass


@pytest.mark.parametrize("within_race_day_run", [True, False])
def test_only_the_race_day_run_waits_for_a_command_that_is_being_refused(
    tmp_path: Path, within_race_day_run: bool
) -> None:
    paths = _paths(tmp_path)
    ledger = progress_ledger_path(paths)
    refused = AcquisitionLock(paths.raw_db, ledger, within_race_day_run=True)
    refused.__enter__()

    def release(_seconds: float) -> None:
        refused.__exit__(None, None, None)

    lock = AcquisitionLock(paths.raw_db, ledger, within_race_day_run=within_race_day_run)
    with patch(
        "jra_van_retriever.acquisition.acquisition_lock.time.sleep", side_effect=release
    ) as sleep:
        if within_race_day_run:
            with lock:
                pass
        else:
            with pytest.raises(AcquisitionBlocked), lock:
                pytest.fail("another command waited for the lock")
            release(0)
    assert sleep.call_count == (1 if within_race_day_run else 0)


def test_checking_for_a_run_does_not_create_its_lock_file(tmp_path: Path) -> None:
    paths = _paths(tmp_path)

    with AcquisitionLock(paths.raw_db, progress_ledger_path(paths)):
        pass

    assert not RaceDayRunLock(paths.raw_db).path.exists()


@pytest.mark.parametrize(
    "start",
    [
        lambda retriever: retriever.retrieve_latest(),
        lambda retriever: retriever.retrieve_historical_basic(),
        lambda retriever: retriever.retrieve_historical(),
        lambda retriever: retriever.retrieve_historical_odds(),
        lambda retriever: retriever.retrieve_historical_odds(plan_only=True),
        lambda retriever: retriever.retrieve_realtime(
            race_date=date(2026, 11, 15),
            jyo_code="05",
            kaiji="05",
            nichiji="04",
            race_number="11",
        ),
        lambda retriever: retriever.retrieve_race_day_odds(date(2026, 11, 15)),
        lambda retriever: retriever.recover_race_day_odds(),
    ],
    ids=[
        "latest",
        "basic",
        "historical",
        "historical-odds",
        "historical-odds-plan",
        "realtime",
        "race-day",
        "recover",
    ],
)
def test_no_retrieval_mode_starts_during_a_race_day_run(
    tmp_path: Path, start: Callable[[JraVanRetriever], object]
) -> None:
    paths = _paths(tmp_path)
    sqlite3.connect(paths.raw_db).close()
    retriever = _retriever(paths)

    with (
        patch("jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen") as popen,
        retriever.race_day_run_lock(),
        pytest.raises(RaceDayRunActive),
    ):
        start(retriever)

    popen.assert_not_called()


def test_latest_keeps_the_lock_while_it_publishes_and_records_the_retrieval(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    retriever = _retriever(paths)
    observed: list[RefreshRecord | None] = []
    before = datetime.now(UTC)

    def publish() -> None:
        observed.append(read_refresh(paths.jvlink_runtime_dir))
        with (
            pytest.raises(AcquisitionBlocked, match="holds the raw database lock"),
            AcquisitionLock(paths.raw_db, progress_ledger_path(paths), within_race_day_run=True),
        ):
            pytest.fail("a capture started during the complete output")
        raise OSError("disk full")

    # -1 only means that JV-Link has nothing new for the DataSpec.
    opened = {"RACE": 0, "DIFN": -1}
    with patch.object(retriever, "_latest") as latest:
        latest.retrieve.return_value = JVLinkExecutionResult(opened, open_returncodes=opened)
        with pytest.raises(OSError, match="disk full"):
            retriever.retrieve_latest(publish)

    latest.retrieve.assert_called_once_with()
    record = read_refresh(paths.jvlink_runtime_dir)
    assert record is not None
    assert observed == [record]
    assert before <= record.started_at <= record.completed_at <= datetime.now(UTC)


def test_a_failed_retrieval_is_not_recorded_and_not_published(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    retriever = _retriever(paths)
    publisher = Mock()

    with patch.object(retriever, "_latest") as latest:
        latest.retrieve.side_effect = RuntimeError("JV-Link failed")
        with pytest.raises(RuntimeError, match="JV-Link failed"):
            retriever.retrieve_latest(publisher)

    publisher.assert_not_called()
    assert read_refresh(paths.jvlink_runtime_dir) is None


@pytest.mark.parametrize(
    ("lines", "errors"),
    [
        (["[JVOpen] RC=-303 (RACE, 20261115000000)"], {"RACE": -303}),
        (
            ["[JVOpen] RC=0 (RACE, 20261115000000)", "[JVStatus] RC=-502 (RACE, 2026)"],
            {"RACE": -502},
        ),
        (
            ["[JVOpen] RC=0 (RACE, 20261115000000)", "[JVRead] RC=-503 (RACE, 2026)"],
            {"RACE": -503},
        ),
        (["[JVInit]sid が設定されていない。RC=-101"], {"JVInit": -101}),
        (["[JVOpen]認証エラー。RC=-301"], {"JVOpen": -301}),
    ],
    ids=["refused", "download", "read", "not initialized", "no DataSpec"],
)
def test_a_failed_retrieval_is_not_recorded_despite_a_normal_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], lines: list[str], errors: dict[str, int]
) -> None:
    paths = _paths(tmp_path)
    retriever = _retriever(paths)
    seed = tmp_path / "setting.xml"
    seed.touch()
    output = ["[JVOpen] RC=0 (SLOP, 20261001000000)", "[JVRead] RC=-1 (SLOP, 2026)", *lines]
    process = Mock(stdout=io.StringIO("".join(f"[INFO] {line}\n" for line in output)))
    process.poll.return_value = 0
    publisher = Mock()

    with (
        patch("jra_van_retriever.workflows.latest.JVLinkSettingBuilder.build", return_value=seed),
        patch("jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen", return_value=process),
    ):
        retriever.retrieve_latest(publisher)

    assert read_refresh(paths.jvlink_runtime_dir) is None
    assert str(errors) in capsys.readouterr().err
    # The manual command still publishes, as before.
    publisher.assert_called_once_with()


def test_a_complete_output_ignores_the_ledger_binding(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    with AcquisitionLock(paths.raw_db, progress_ledger_path(paths)) as lock:
        lock.bind()
    moved = replace(paths, jvlink_runtime_dir=tmp_path / "other-runtime")

    with publication_lock(moved):
        pass
    with (
        pytest.raises(AcquisitionBlocked, match="another ledger"),
        AcquisitionLock(moved.raw_db, progress_ledger_path(moved)),
    ):
        pytest.fail("a retrieval used another ledger")


def test_rebuild_needs_only_the_data_config_and_ignores_unresolved_work(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    with sqlite3.connect(paths.raw_db) as connection:
        connection.execute("CREATE TABLE ARCHIVE_CAPTURE_LOG (status TEXT)")
        connection.execute("INSERT INTO ARCHIVE_CAPTURE_LOG VALUES ('running')")
    paths.jvlink_runtime_dir.mkdir()
    with sqlite3.connect(progress_ledger_path(paths)) as connection:
        connection.execute("CREATE TABLE race_specs (state TEXT)")
        connection.execute("INSERT INTO race_specs VALUES ('running')")
    config = _data_config(tmp_path, paths)

    with patch("data.storage.snapshot_builder.SnapshotBuilder.rebuild", return_value={"T": 1}):
        result = CliRunner().invoke(app, ["preprocess", "rebuild", "--data-config", str(config)])

    assert result.exit_code == 0
    assert result.stdout == "processed snapshot published: 1 tables\n"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["preprocess", "rebuild"], "preprocess rebuild refused: race-day-odds is running"),
        (["--retrieve", "--mode=latest"], "retrieval refused: race-day-odds is running"),
        (
            ["--retrieve", "--mode=historical-odds", "--plan-only"],
            "retrieval refused: race-day-odds is running",
        ),
        (
            ["--retrieve", "--mode=race-day-odds", "--date", "2026-11-15"],
            "retrieval refused: race-day-odds is running",
        ),
    ],
)
def test_a_refused_command_reports_one_line_and_changes_nothing(
    tmp_path: Path, arguments: list[str], message: str
) -> None:
    paths = _paths(tmp_path)
    sqlite3.connect(paths.raw_db).close()
    config = _data_config(tmp_path, paths)
    text = _JVLINK_CONFIG.read_text(encoding="utf-8")
    for name in ("JVLinkToSQLite.exe", "setting.xml"):
        (tmp_path / name).touch()
        assert f'"C:/JVLinkToSQLite/{name}"' in text
        text = text.replace(f"C:/JVLinkToSQLite/{name}", (tmp_path / name).as_posix())
    jvlink_config = tmp_path / "jvlink.toml"
    jvlink_config.write_text(text, encoding="utf-8")
    options = ["--data-config", str(config)]
    if arguments[0] == "--retrieve":
        options += ["--jvlink-config", str(jvlink_config)]

    with (
        patch("jra_van_retriever.acquisition.jvlink_runner.subprocess.Popen") as popen,
        RaceDayRunLock(paths.raw_db),
    ):
        result = CliRunner().invoke(app, [*arguments, *options])

    assert result.exit_code == 1
    assert result.stderr.startswith(message)
    assert result.stderr.count("\n") == 1
    popen.assert_not_called()
    assert not paths.processed_dir.exists()


def test_refresh_record_round_trips_with_its_time_zone(tmp_path: Path) -> None:
    started = datetime(2026, 12, 25, 21, 0, tzinfo=UTC)
    record = RefreshRecord(started, started + timedelta(minutes=2))

    assert read_refresh(tmp_path) is None
    write_refresh(tmp_path, record)

    assert read_refresh(tmp_path) == record
    assert [path.name for path in (tmp_path / "race-day").iterdir()] == ["refresh.json"]


def test_a_state_file_in_use_is_replaced_after_a_moment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replace_file = os.replace
    refusals = iter([True, True])

    def replacing(source: Path, target: Path) -> None:
        if next(refusals, False):
            raise PermissionError("in use")
        replace_file(source, target)

    monkeypatch.setattr("jra_van_retriever.progress.race_day_state.os.replace", replacing)
    monkeypatch.setattr("jra_van_retriever.progress.race_day_state.time.sleep", lambda _: None)
    path = tmp_path / "20261226.json"

    write_state(path, {"outcome": "completed"})

    assert read_state(path) == {"format_version": 1, "outcome": "completed"}


@pytest.mark.parametrize("content", ["{", "[]", '{"format_version": 2}', "\udcff"])
def test_an_unusable_state_file_is_moved_aside_and_read_as_missing(
    tmp_path: Path, content: str
) -> None:
    path = tmp_path / "20261226.json"
    path.write_bytes(content.encode("utf-8", errors="surrogateescape"))

    assert read_state(path) is None

    assert not path.exists()
    assert path.with_name("20261226.json.invalid").exists()
    write_state(path, {"outcome": "completed"})
    assert read_state(path) == {"format_version": 1, "outcome": "completed"}


@pytest.mark.parametrize(
    "values",
    [
        {"started_at": "2026-12-25T21:00:00+00:00"},
        {"started_at": "2026-12-25T21:00:00", "completed_at": "2026-12-25T21:02:00"},
        {"started_at": "yesterday", "completed_at": "today"},
    ],
)
def test_an_incomplete_refresh_record_never_counts_as_a_success(
    tmp_path: Path, values: dict[str, object]
) -> None:
    write_state(tmp_path / "race-day" / "refresh.json", values)

    assert read_refresh(tmp_path) is None
