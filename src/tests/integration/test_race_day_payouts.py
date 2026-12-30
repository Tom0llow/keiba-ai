"""Tests for retrieving provisional payouts with a fake JV-Link process (ADR-066)."""

import json
import sqlite3
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from jra_van_retriever.acquisition.acquisition_lock import (
    AcquisitionBlocked,
    AcquisitionLock,
    RaceDayRunLock,
)
from jra_van_retriever.acquisition.jvlink_runner import (
    JVLinkExecutionResult,
    JVLinkToSQLiteError,
    JVLinkToSQLiteRunner,
)
from jra_van_retriever.acquisition.setting_xml import JVLinkSettingBuilder
from jra_van_retriever.workflows.race_day_payouts import (
    ProvisionalPayouts,
    RaceDayPayoutRetriever,
)
from tests.payout_fixtures import payout_row

DAY = date(2027, 1, 10)
RACE_1, RACE_2 = "2027011006010401", "2027011006010402"

type Response = Callable[[Path], JVLinkExecutionResult]


class FakeRunner:
    """Write one response into the database that the retriever chose."""

    def __init__(self, database: Path, response: Response, settings: list[ET.Element]) -> None:
        self._database = database
        self._response = response
        self._settings = settings

    def assert_not_running(self) -> None:
        return None

    def execute(
        self, setting: Path, *, skip_last_modified_update: bool = False
    ) -> JVLinkExecutionResult:
        assert skip_last_modified_update
        self._settings.append(ET.parse(setting).getroot())
        return self._response(self._database)


class Setup:
    """Hold a retriever whose next response a test can choose."""

    def __init__(self, root: Path) -> None:
        seed = root / "seed.xml"
        keys = "<JVKaisaiDateKey><KaisaiDate>2026-03-02T00:00:00</KaisaiDate></JVKaisaiDateKey>"
        specs = "".join(
            f"<JVDataSpecSetting><IsEnabled>true</IsEnabled><DataSpec>{spec}</DataSpec>{keys}"
            "</JVDataSpecSetting>"
            for spec in ("0B12", "0B14")
        )
        seed.write_text(
            "<JVLinkToSQLiteSetting><Details>"
            + "".join(
                f"<{name}><IsEnabled>true</IsEnabled><DataSpecSettings>{content}"
                f"</DataSpecSettings></{name}>"
                for name, content in (
                    ("JVNormalUpdateSetting", ""),
                    ("JVSetupDataUpdateSetting", ""),
                    ("JVRealTimeDataUpdateSetting", specs),
                )
            )
            + "</Details></JVLinkToSQLiteSetting>",
            encoding="utf-8",
        )
        self.raw_db = root / "race.db"
        self.raw_db.write_bytes(b"unchanged")
        self.ledger = root / "ledger.db"
        self.directory = root / "run" / "race-day"
        self.settings: list[ET.Element] = []
        self.response: Response = lambda _database: JVLinkExecutionResult({})
        self.retriever = RaceDayPayoutRetriever(
            lambda database: cast(
                JVLinkToSQLiteRunner,
                FakeRunner(database, lambda path: self.response(path), self.settings),
            ),
            JVLinkSettingBuilder(seed),
            self.raw_db,
            self.ledger,
            root / "run",
        )


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def respond(
    payouts: Sequence[dict[str, object]], races: Sequence[tuple[str, str]] = ()
) -> Response:
    def write(database: Path) -> JVLinkExecutionResult:
        cards = [
            {**{key: row[key] for key in list(row)[:6]}, "headDataKubun": kubun}
            for race_id, kubun in races
            for row in (payout_row(race_id),)
        ]
        with closing(sqlite3.connect(database)) as connection, connection:
            for table, rows in (("RT_HR_PAY", payouts), ("RT_RA_RACE", cards)):
                if rows:
                    columns = list(rows[0])
                    connection.execute(
                        f"CREATE TABLE {table} ({', '.join(f'{name} TEXT' for name in columns)})"
                    )
                    connection.executemany(
                        f"INSERT INTO {table} VALUES ({', '.join('?' for _ in columns)})",
                        [tuple(row.values()) for row in rows],
                    )
        return JVLinkExecutionResult({})

    return write


def test_the_response_is_kept_without_touching_the_raw_database(setup: Setup) -> None:
    rows = [payout_row(RACE_1, kubun="1"), payout_row(RACE_2, kubun="1")]
    other_day = payout_row("2027010906010301", kubun="1")
    setup.response = respond([*rows, other_day], [(RACE_1, "7"), (RACE_2, "9")])

    assert setup.retriever.retrieve(DAY) == 2

    assert setup.retriever.read(DAY) == ProvisionalPayouts(
        tuple(cast(dict[str, str | None], row) for row in rows), (RACE_2,)
    )
    assert setup.raw_db.read_bytes() == b"unchanged"
    (setting,) = setup.settings
    enabled = {
        item.findtext("DataSpec"): item.findtext("IsEnabled")
        for item in setting.iter("JVDataSpecSetting")
    }
    assert enabled == {"0B12": "true", "0B14": "false"}
    assert setting.findtext("Details/JVNormalUpdateSetting/IsEnabled") == "false"
    dates = {
        item.findtext("DataSpec"): item.findtext("JVKaisaiDateKey/KaisaiDate")
        for item in setting.iter("JVDataSpecSetting")
    }
    assert dates["0B12"] == "2027-01-10T00:00:00"


def test_a_response_without_data_keeps_the_earlier_one(setup: Setup) -> None:
    setup.response = respond([payout_row(RACE_1, kubun="1")])
    setup.retriever.retrieve(DAY)
    # JVLinkToSQLite creates no database for JVOpen -1.
    setup.response = lambda _database: JVLinkExecutionResult(
        {"0B12": -1}, no_data_specs=frozenset({"0B12"})
    )

    assert setup.retriever.retrieve(DAY) == 0
    assert len(setup.retriever.read(DAY).rows) == 1


@pytest.mark.parametrize(
    "result",
    [
        JVLinkExecutionResult({}, fatal_returncodes={"0B12": -303}),
        JVLinkExecutionResult({}, other_errors={"JVInit": -103}),
    ],
)
def test_a_jvlink_error_discards_the_response(setup: Setup, result: JVLinkExecutionResult) -> None:
    def write_then_fail(database: Path) -> JVLinkExecutionResult:
        respond([payout_row(RACE_1, kubun="1")])(database)
        return result

    setup.response = write_then_fail

    with pytest.raises(JVLinkToSQLiteError, match="JV-Link returned"):
        setup.retriever.retrieve(DAY)
    assert setup.retriever.read(DAY) == ProvisionalPayouts((), ())


def test_a_timeout_discards_the_response_and_releases_the_lock(setup: Setup) -> None:
    def time_out(database: Path) -> JVLinkExecutionResult:
        respond([payout_row(RACE_1, kubun="1")])(database)
        raise JVLinkToSQLiteError("JVLinkToSQLite timed out after 30.0 seconds")

    setup.response = time_out
    with pytest.raises(JVLinkToSQLiteError, match="timed out"):
        setup.retriever.retrieve(DAY)
    assert setup.retriever.read(DAY) == ProvisionalPayouts((), ())

    setup.response = respond([payout_row(RACE_1, kubun="1")])
    assert setup.retriever.retrieve(DAY) == 1


def test_another_acquisition_refuses_the_retrieval(setup: Setup) -> None:
    with (
        AcquisitionLock(setup.raw_db, setup.ledger, allow_unresolved_capture=True),
        pytest.raises(AcquisitionBlocked),
    ):
        setup.retriever.retrieve(DAY)

    assert setup.settings == []


def test_the_holder_of_the_run_lock_may_retrieve(setup: Setup) -> None:
    setup.response = respond([payout_row(RACE_1, kubun="1")])

    with RaceDayRunLock(setup.raw_db):
        assert setup.retriever.retrieve(DAY) == 1


@pytest.mark.parametrize(
    "state",
    [
        "{",
        json.dumps({"format_version": 2, "rows": [], "cancelled": []}),
        json.dumps({"format_version": 1, "rows": [{"idYear": "2027"}], "cancelled": []}),
        json.dumps({"format_version": 1, "rows": [], "cancelled": None}),
    ],
)
def test_an_unusable_file_counts_as_no_payouts(setup: Setup, state: str) -> None:
    setup.directory.mkdir(parents=True)
    (setup.directory / "payouts-20270110.json").write_text(state, encoding="utf-8")

    assert setup.retriever.read(DAY) == ProvisionalPayouts((), ())


def test_a_file_that_cannot_be_read_now_is_not_taken_for_missing(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup.response = respond([payout_row(RACE_1, kubun="1")])
    setup.retriever.retrieve(DAY)

    with monkeypatch.context() as held:
        held.setattr(Path, "read_bytes", Mock(side_effect=PermissionError(13, "in use")))
        with pytest.raises(PermissionError):
            setup.retriever.read(DAY)

    assert len(setup.retriever.read(DAY).rows) == 1


def test_files_older_than_two_weeks_are_removed(setup: Setup) -> None:
    setup.directory.mkdir(parents=True)
    for name in ("payouts-20261226.json", "payouts-20261227.json", "profit.json"):
        (setup.directory / name).touch()
    setup.response = respond([payout_row(RACE_1, kubun="1")])

    setup.retriever.retrieve(DAY)

    assert {path.name for path in setup.directory.iterdir()} == {
        "payouts-20261227.json",
        "payouts-20270110.json",
        "profit.json",
    }
