"""Tests for the record of sent races, which must survive any interruption."""

from pathlib import Path

import pytest

from purchasing.journal import JournalError, Outcome, PurchaseJournal
from purchasing.order import parse_order
from tests.purchase_fixtures import BETS, NOW, RACE_ID

ORDER = parse_order(RACE_ID, "16:08", BETS)


@pytest.fixture
def journal(tmp_path: Path) -> PurchaseJournal:
    return PurchaseJournal(tmp_path / "state")


def _outcomes(journal: PurchaseJournal) -> list[tuple[str, int, str]]:
    return [
        (race.race_id, sum(bet.stake_yen for bet in race.bets), race.outcome)
        for race in journal.sent_races()
    ]


def test_a_race_can_be_sent_once_even_from_another_checkout(tmp_path: Path) -> None:
    PurchaseJournal(tmp_path).begin_sending(ORDER, NOW)

    with pytest.raises(JournalError, match="sent before"):
        PurchaseJournal(tmp_path).begin_sending(ORDER, NOW)
    assert _outcomes(PurchaseJournal(tmp_path)) == [(RACE_ID, 700, "unknown")]


def test_a_mistyped_meeting_or_day_number_is_still_the_same_race(
    journal: PurchaseJournal,
) -> None:
    journal.begin_sending(ORDER, NOW)

    for mistyped in ("2026122610020111", "2026122610010211"):
        with pytest.raises(JournalError, match="sent before"):
            journal.begin_sending(parse_order(mistyped, "16:08", BETS), NOW)
    assert len(journal.sent_races()) == 1


def test_a_purchase_that_the_system_saw_stays(journal: PurchaseJournal) -> None:
    journal.begin_sending(ORDER, NOW)
    journal.finish(RACE_ID, "accepted", NOW, by_person=False)

    with pytest.raises(JournalError, match="already settled"):
        journal.finish(RACE_ID, "not_accepted", NOW, by_person=True)
    assert _outcomes(journal) == [(RACE_ID, 700, "accepted")]


@pytest.mark.parametrize(
    ("outcome", "by_person", "corrected"),
    [
        ("not_accepted", False, "accepted"),
        ("not_accepted", True, "accepted"),
        ("accepted", True, "not_accepted"),
    ],
)
def test_a_person_can_correct_an_outcome(
    journal: PurchaseJournal, outcome: Outcome, by_person: bool, corrected: Outcome
) -> None:
    journal.begin_sending(ORDER, NOW)
    journal.finish(RACE_ID, outcome, NOW, by_person=by_person)

    journal.finish(RACE_ID, corrected, NOW, by_person=True)

    assert _outcomes(journal) == [(RACE_ID, 700, corrected)]


def test_a_person_settles_an_unknown_outcome(journal: PurchaseJournal) -> None:
    journal.begin_sending(ORDER, NOW)
    journal.finish(RACE_ID, "unknown", NOW, by_person=False)
    assert _outcomes(journal) == [(RACE_ID, 700, "unknown")]

    journal.finish(RACE_ID, "not_accepted", NOW, by_person=True)

    assert _outcomes(journal) == [(RACE_ID, 700, "not_accepted")]


@pytest.mark.parametrize("content", [b"", b"{", b'{"outcome": "maybe"}', b"[]", b"\xff"])
def test_a_damaged_result_counts_as_unknown(
    journal: PurchaseJournal, tmp_path: Path, content: bytes
) -> None:
    journal.begin_sending(ORDER, NOW)
    (tmp_path / "state" / "races" / f"{RACE_ID}.result.json").write_bytes(content)

    assert _outcomes(journal) == [(RACE_ID, 700, "unknown")]


def test_a_damaged_sending_record_stops_everything(
    journal: PurchaseJournal, tmp_path: Path
) -> None:
    journal.begin_sending(ORDER, NOW)
    (tmp_path / "state" / "races" / f"{RACE_ID}.sending.json").write_bytes(b"")

    with pytest.raises(JournalError, match="cannot be read"):
        journal.sent_races()

    # A power cut can leave this; the person has a way out, and the race stays blocked.
    journal.finish(RACE_ID, "not_accepted", NOW, by_person=True)
    assert _outcomes(journal) == [(RACE_ID, 0, "not_accepted")]
    with pytest.raises(JournalError, match="sent before"):
        journal.begin_sending(ORDER, NOW)


def test_a_race_that_was_not_sent_has_no_outcome(journal: PurchaseJournal) -> None:
    with pytest.raises(JournalError, match="was not sent"):
        journal.finish(RACE_ID, "accepted", NOW, by_person=True)
    assert journal.sent_races() == ()


def test_the_first_stop_reason_is_kept(journal: PurchaseJournal) -> None:
    assert journal.stop_reason is None
    journal.stop("first")
    journal.stop("second")

    assert journal.stop_reason == "first"


def test_a_stop_mark_that_cannot_be_read_still_stops(
    journal: PurchaseJournal, tmp_path: Path
) -> None:
    journal.stop("why")
    (tmp_path / "state" / "stopped").write_bytes(b"\xff")

    assert journal.stop_reason == "the stop mark cannot be read"
