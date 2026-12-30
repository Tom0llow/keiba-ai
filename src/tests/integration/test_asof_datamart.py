"""Tests for building, publishing and reading the as-of history datamart."""

import itertools
import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest
from typer.testing import CliRunner

from data.loader.file_hash import file_sha256
from main import app
from make_datamart.asof_builder import AsofDatamartBuilder
from make_datamart.tables.asof import (
    AsofFeaturesRead,
    read_asof_combination_results,
    read_asof_features,
    read_asof_labels,
    read_asof_quinella,
)
from make_features.asof_history.card import calculate_base
from make_features.asof_history.contract import (
    ASOF_COLUMNS,
    BASE_COLUMNS,
    CENTRAL_VENUES,
    contract_sha256,
)
from make_features.asof_history.field import RaceFeatures, calculate_race
from make_features.asof_history.source import KEY_COLUMNS, QUINELLA_PAIRS, UnusedRaces
from tests.asof_fixtures import (
    TARGET_DAY,
    RawRace,
    RawWorld,
    decoded,
    paid_combinations,
    quotes,
    raw_race,
    result_rows,
    results,
    small_world,
)

pytestmark = pytest.mark.integration
NAMES = [column.name for column in ASOF_COLUMNS]
EXPECTED = Path(__file__).resolve().parents[1] / "data" / "asof_history_expected.json"
runner = CliRunner()


@pytest.fixture(scope="module")
def world() -> RawWorld:
    return small_world()


def _build(world: RawWorld, root: Path, *options: str) -> tuple[int, str, Path]:
    processed, output = root / "processed", root / "asof"
    snapshot = world.write(processed)
    arguments = {
        "--processed-root": str(processed),
        "--snapshot-id": snapshot,
        "--target-start": "2005-02-05",
        "--target-end": TARGET_DAY.isoformat(),
        "--output": str(output),
        **dict(zip(options[::2], options[1::2], strict=True)),
    }
    result = runner.invoke(
        app, ["datamart", "build-asof", *(part for pair in arguments.items() for part in pair)]
    )
    return result.exit_code, result.stdout + result.stderr, output


def _published(world: RawWorld, root: Path) -> tuple[Path, str]:
    root.mkdir(exist_ok=True)
    code, text, output = _build(world, root)
    assert code == 0, text
    identity = file_sha256(output / "manifest.json")
    assert f"manifest_sha256={identity}" in text
    return output, identity


def _read(world: RawWorld, root: Path) -> AsofFeaturesRead:
    output, identity = _published(world, root)
    return read_asof_features(output, manifest_sha256=identity)


def _values(rows: pa.Table, race_id: str) -> np.ndarray:
    table = rows.filter(pa.compute.equal(rows["race_id"], race_id)).select(NAMES)
    return np.stack([column.to_numpy() for column in table.columns], axis=1)


@pytest.fixture(scope="module")
def published(world: RawWorld, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    return _published(world, tmp_path_factory.mktemp("published"))


def test_published_rows_races_and_labels_describe_the_same_runners(
    world: RawWorld, published: tuple[Path, str]
) -> None:
    path, identity = published
    features = read_asof_features(path, manifest_sha256=identity)
    labels = read_asof_labels(path, manifest_sha256=identity)

    assert features.rows.column_names == ["race_id", "horse_id", "horse_number", *NAMES]
    assert features.races.num_rows == 10  # two flat races on each of five Saturdays
    assert labels.num_rows == features.rows.num_rows == 85
    race = features.races.to_pylist()[-2]
    target = world.race(TARGET_DAY)
    assert race["race_id"] == target.race_id
    assert race["race_date"] == TARGET_DAY
    assert race["scheduled_start_at"].isoformat() == "2005-03-05T06:00:00+00:00"
    assert race["scheduled_start_at"] - race["freeze_at"] == timedelta(minutes=5)
    assert race["quote_published_at"] == race["freeze_at"]
    label = labels.filter(pa.compute.equal(labels["race_id"], target.race_id)).to_pylist()
    assert [row["finish_position"] for row in label] == [
        int(str(row["KakuteiJyuni"])) for row in target.se
    ]
    # Usable from midnight (JST) eight days after the race.
    assert label[0]["label_usable_after"].isoformat() == "2005-03-12T15:00:00+00:00"
    assert features.manifest["rules_sha256"] == contract_sha256()
    assert not {"finish_position", "abnormal_code", "final_win_odds"} & set(NAMES)


def test_published_combinations_follow_the_runners_of_their_race(
    world: RawWorld, published: tuple[Path, str]
) -> None:
    path, identity = published
    races = read_asof_features(path, manifest_sha256=identity).races
    quinella = read_asof_quinella(path, manifest_sha256=identity)
    combinations = read_asof_combination_results(path, manifest_sha256=identity)

    assert quinella["race_id"].equals(races["race_id"])
    assert combinations["race_id"].equals(races["race_id"])
    target = world.race(TARGET_DAY)
    row = races["race_id"].to_pylist().index(target.race_id)
    frozen, result = quinella.to_pylist()[row], combinations.to_pylist()[row]
    pairs = list(itertools.combinations(range(1, 10), 2))
    assert frozen["quinella_published_at"] == races["freeze_at"][row].as_py()
    freeze_row = target.o2[3]  # five minutes before the start
    slot = QUINELLA_PAIRS.index
    assert frozen["odds"] == pytest.approx(
        [int(str(freeze_row[f"OddsUmarenInfo{slot(pair)}Odds"])) / 10 for pair in pairs]
    )
    raw = result_rows(target)
    final = raw["NL_O2_ODDS_UMAREN"][0]
    assert result["final_quinella_odds"] == pytest.approx(
        [int(str(final[f"OddsUmarenInfo{slot(pair)}Odds"])) / 10 for pair in pairs]
    )
    wide = raw["NL_O3_ODDS_WIDE"][0]
    for column, name in (("final_wide_low", "OddsLow"), ("final_wide_high", "OddsHigh")):
        assert result[column] == pytest.approx(
            [int(str(wide[f"OddsWideInfo{slot(pair)}{name}"])) / 10 for pair in pairs]
        )
    assert result["final_wide_low"] != result["final_wide_high"]
    assert result["final_trio_odds"] == pytest.approx(
        [int(str(item["OddsSanrenInfoOdds"])) / 10 for item in raw["NL_O5_OddsSanrenInfo"]]
    )
    paid = paid_combinations(target)
    for name, size in (("win", 1), ("quinella", 2), ("wide", 2), ("trio", 3)):
        listed = itertools.combinations(range(1, 10), size)
        amounts = result[f"{name}_payouts"]
        assert [
            chosen for chosen, paid_out in zip(listed, amounts, strict=True) if paid_out
        ] == sorted(paid[name])
    assert (result["payout_status"], result["unlisted_payouts"]) == ("final", 0)


def test_the_builder_equals_the_race_day_calculation(
    world: RawWorld, published: tuple[Path, str]
) -> None:
    path, identity = published
    rows = read_asof_features(path, manifest_sha256=identity).rows
    target = world.race(TARGET_DAY)
    stored = _values(rows, target.race_id)
    numbers = np.arange(1.0, 10.0)
    start = 12847 * 1440 + 900  # 2005-03-05 15:00

    from_stored = calculate_race(
        stored[:, : len(BASE_COLUMNS)].astype(np.float32), numbers, start, *quotes(target)
    )
    assert isinstance(from_stored, RaceFeatures)
    np.testing.assert_array_equal(from_stored.values, stored)
    frozen = read_asof_quinella(path, manifest_sha256=identity).to_pylist()[-2]
    assert frozen["race_id"] == target.race_id
    np.testing.assert_array_equal(from_stored.quinella_odds.astype(np.float32), frozen["odds"])

    card = _blank_unknown(target).with_ra(headDataKubun="2")
    today = world.replacing(card, _blank_unknown(world.race(TARGET_DAY, 2)))
    races, entries, workouts = decoded(today, card_days=[TARGET_DAY])
    base = calculate_base(races, entries, workouts, races.race_id == target.race_id)
    on_the_day = calculate_race(base.values, numbers, start, *quotes(target))
    assert isinstance(on_the_day, RaceFeatures)
    np.testing.assert_allclose(on_the_day.values, stored, rtol=1e-6, atol=1e-6)


def _blank_unknown(race: RawRace) -> RawRace:
    """Replace everything a card does not know: the last horse wins, nobody else places."""
    changed = race.with_ra(TenkoBabaSibaBabaCD="4", TenkoBabaDirtBabaCD="4")
    for index, row in enumerate(race.se):
        changed = changed.with_entry(
            index + 1,
            KisyuCodeBefore=row["KisyuCode"],
            KisyuCode="J8888",
            FutanBefore=row["Futan"],
            Futan="600",
            MinaraiCDBefore=row["MinaraiCD"],
            MinaraiCD="2",
            IJyoCD="0",
            KakuteiJyuni="01" if index == len(race.se) - 1 else "00",
            Time="0000",
            Odds="0000",
            HaronTimeL3="000",
            **{f"Jyuni{corner}c": "00" for corner in range(1, 5)},
        )
    return changed


def test_a_race_ignores_later_races_and_results_it_could_not_know(
    world: RawWorld, tmp_path: Path
) -> None:
    day = date(2005, 2, 19)
    expected = _read(world, tmp_path / "full")
    visible = tuple(
        _blank_unknown(race) if race.day > day - timedelta(days=8) else race
        for race in world.races
        if race.day <= day
    )
    actual = _read(replace(world, races=visible), tmp_path / "cut")

    for number in (1, 2):
        race_id = world.race(day, number).race_id
        np.testing.assert_allclose(
            _values(actual.rows, race_id), _values(expected.rows, race_id), rtol=1e-6, atol=1e-6
        )


@pytest.mark.parametrize(("age", "changes"), [(7, False), (8, True)])
def test_only_results_at_least_eight_days_old_matter(
    world: RawWorld, tmp_path: Path, age: int, changes: bool
) -> None:
    target = world.race(TARGET_DAY)
    horses = [str(row["KettoNum"]) for row in target.se]
    races = [
        raw_race(
            TARGET_DAY - timedelta(days=age),
            9,
            horses=horses,
            finishes=finishes,
            odds=[3.0, 4.0, 5.0, 6.0, 8.0, 9.0, 15.0, 30.0, 60.0],
        )
        for finishes in (list(range(1, 10)), list(range(9, 0, -1)))
    ]
    first, second = (
        _values(_read(world.replacing(race), tmp_path / str(index)).rows, target.race_id)
        for index, race in enumerate(races)
    )
    assert np.array_equal(first, second, equal_nan=True) is not changes


def test_local_overseas_and_cancelled_races_change_nothing(
    world: RawWorld, tmp_path: Path, published: tuple[Path, str]
) -> None:
    path, identity = published
    horses = [str(row["KettoNum"]) for row in world.race(TARGET_DAY).se]
    extra = [
        raw_race(date(2005, 1, 20), 7, horses=horses, finishes=range(1, 10), odds=[5.0] * 9)
        for _ in range(3)
    ]
    outsiders = (
        _at_venue(extra[0], "44"),
        _at_venue(extra[1], "A6"),
        extra[2].with_ra(headDataKubun="9"),
    )
    assert not {"44", "A6"} & set(CENTRAL_VENUES)
    actual = _read(world.replacing(*outsiders), tmp_path)
    expected = read_asof_features(path, manifest_sha256=identity)

    assert actual.races.equals(expected.races)
    for name in NAMES:
        np.testing.assert_allclose(
            actual.rows[name].to_numpy(), expected.rows[name].to_numpy(), rtol=1e-6, atol=1e-6
        )


def _at_venue(race: RawRace, venue: str) -> RawRace:
    return replace(
        race,
        ra={**race.ra, "idJyoCD": venue},
        se=tuple({**row, "idJyoCD": venue} for row in race.se),
        o1=(),
        o2=(),
    )


def test_a_horse_excluded_after_freeze_stays_and_an_unpriced_one_leaves(
    world: RawWorld, tmp_path: Path
) -> None:
    target = world.race(TARGET_DAY)
    changed = target.with_entry(2, IJyoCD="3", KakuteiJyuni="00", Time="0000")
    changed = replace(
        changed,
        o1=tuple({**row, "OddsTansyoInfo4Odds": "****"} for row in target.o1),
    )
    root = tmp_path / "excluded"
    output, identity = _published(world.replacing(changed), root)
    rows = read_asof_features(output, manifest_sha256=identity, columns=["fn", "fn_now"]).rows
    labels = read_asof_labels(output, manifest_sha256=identity)
    row = [item for item in rows.to_pylist() if item["race_id"] == target.race_id]
    label = [item for item in labels.to_pylist() if item["race_id"] == target.race_id]

    assert [item["horse_number"] for item in row] == [1, 2, 3, 4, 6, 7, 8, 9]
    assert {(item["fn"], item["fn_now"]) for item in row} == {(9.0, 8.0)}
    assert (label[1]["started"], label[1]["finish_position"]) == (False, None)
    assert label[1]["abnormal_code"] == 3
    result = next(
        item
        for item in read_asof_combination_results(output, manifest_sha256=identity).to_pylist()
        if item["race_id"] == target.race_id
    )
    # Horse 2 leaves its pairs without final odds; horse 5 is no runner at all.
    runners = [1, 2, 3, 4, 6, 7, 8, 9]
    pairs = list(itertools.combinations(runners, 2))
    assert [
        pair
        for pair, odds in zip(pairs, result["final_quinella_odds"], strict=True)
        if odds is None
    ] == [pair for pair in pairs if 2 in pair]
    assert result["payout_status"] == "final"
    outside = [
        chosen for pool in paid_combinations(changed).values() for chosen in pool if 5 in chosen
    ]
    assert result["unlisted_payouts"] == len(outside)


def test_a_race_without_a_quinella_or_a_payout_row_keeps_its_place(
    world: RawWorld, tmp_path: Path
) -> None:
    target = replace(world.race(TARGET_DAY), o2=())
    tables = world.replacing(target).tables()
    identities = np.array(
        ["".join(row.values()) for row in tables["NL_HR_PAY"].select(KEY_COLUMNS).to_pylist()]
    )
    tables["NL_HR_PAY"] = tables["NL_HR_PAY"].filter(pa.array(identities != target.race_id))
    with patch.object(RawWorld, "tables", return_value=tables):
        output, identity = _published(world, tmp_path / "gaps")
    quinella = read_asof_quinella(output, manifest_sha256=identity).to_pylist()[-2]
    result = read_asof_combination_results(output, manifest_sha256=identity).to_pylist()[-2]

    assert quinella["race_id"] == result["race_id"] == target.race_id
    assert (quinella["quinella_published_at"], set(quinella["odds"])) == (None, {None})
    assert result["payout_status"] == "payout_missing"
    assert result["win_payouts"] is None
    assert None not in result["final_quinella_odds"]


def test_the_manifest_counts_results_created_after_their_boundary(
    world: RawWorld, tmp_path: Path
) -> None:
    # The first target runs on 2005-02-05; a result is usable eight days after its race.
    late = world.race(date(2005, 1, 29)).with_ra(headMakeDate="20050206")
    in_time = world.race(date(2005, 1, 29), 2).with_ra(headMakeDate="20050205")
    before_targets = world.race(date(2005, 1, 8)).with_ra(headMakeDate="20050120")
    old_but_late = world.race(date(2004, 1, 10)).with_ra(headMakeDate="20050301")
    cancelled = world.race(date(2004, 1, 17)).with_ra(headDataKubun="9")
    waiting = world.race(date(2004, 1, 24)).with_ra(headDataKubun="5")
    changed = world.replacing(late, in_time, before_targets, old_but_late, cancelled, waiting)
    features = _read(changed, tmp_path)

    used = [
        race for race in changed.races if race.day.year >= 1998 and race.ra["headDataKubun"] == "7"
    ]
    assert features.manifest["history"] == {
        "races": len(used),
        "entries": sum(len(race.se) for race in used),
        "entries_without_number": 0,
        "races_created_after_boundary": 2,
        "races_without_result": 1,
        "races_cancelled": 1,
    }


def test_target_races_that_cannot_be_used_are_held_and_not_lost(
    world: RawWorld, tmp_path: Path
) -> None:
    waiting = world.race(TARGET_DAY).with_ra(headDataKubun="5")
    jump = world.race(date(2005, 2, 19), 5).with_ra(headDataKubun="5")
    empty = replace(world.race(TARGET_DAY, 2), se=())
    unknown = world.race(date(2005, 2, 12)).with_ra(TrackCD="00")
    undecided = world.race(date(2005, 2, 12), 2)
    for number in range(1, 9):
        undecided = undecided.with_entry(number, KakuteiJyuni="00", Time="0000", Odds="0000")
    changed = world.replacing(waiting, jump, empty, unknown, undecided)
    features = _read(changed, tmp_path)

    assert {item["race_id"]: (item["stage"], item["reason"]) for item in features.held} == {
        waiting.race_id: ("result", "result_not_final"),
        empty.race_id: ("card", "card_missing"),
        unknown.race_id: ("card", "track_unknown"),
        undecided.race_id: ("result", "result_missing"),
    }
    assert features.races.num_rows == 6
    history = features.manifest["history"]
    assert isinstance(history, dict)
    # The waiting flat and jump races, and the two final races without a winner.
    assert history["races_without_result"] == 4


def test_a_horse_on_the_entry_list_only_changes_nothing(world: RawWorld, tmp_path: Path) -> None:
    target = world.race(TARGET_DAY)
    past = world.race(date(2005, 2, 12))
    running = {row["KettoNum"] for race in (target, past) for row in race.se}
    absent = next(str(row["KettoNum"]) for row in world.um if row["KettoNum"] not in running)
    plain = _read(world, tmp_path / "plain")
    listed = _read(
        world.replacing(target.with_listed_horse(absent), past.with_listed_horse(absent)),
        tmp_path / "listed",
    )
    assert listed.held == plain.held == ()
    assert listed.rows.equals(plain.rows)
    assert listed.races.equals(plain.races)
    history = listed.manifest["history"]
    assert isinstance(history, dict)
    assert history["entries_without_number"] == 2


def test_a_race_whose_winner_had_no_quote_is_held(world: RawWorld, tmp_path: Path) -> None:
    target = world.race(TARGET_DAY)
    winner = next(int(str(row["Umaban"])) for row in target.se if row["KakuteiJyuni"] == "01")
    changed = replace(
        target, o1=tuple({**row, f"OddsTansyoInfo{winner - 1}Odds": "----"} for row in target.o1)
    )
    features = _read(world.replacing(changed), tmp_path)

    assert features.held == (
        {"race_id": target.race_id, "stage": "result", "reason": "winner_without_quote"},
    )
    assert target.race_id not in features.races["race_id"].to_pylist()


def test_a_winner_without_a_permanent_number_keeps_the_race_in_the_history(
    world: RawWorld, tmp_path: Path
) -> None:
    day = TARGET_DAY - timedelta(days=14)
    target = world.race(TARGET_DAY)
    horses = [str(row["KettoNum"]) for row in target.se]
    past = raw_race(day, 9, horses=horses, finishes=range(1, 10), odds=[5.0] * 9)
    unnamed = past.with_entry(1, KettoNum="0000000000")
    undecided = unnamed.with_entry(1, KettoNum="0000000000", KakuteiJyuni="00")
    starts = [
        _values(_read(world.replacing(race), tmp_path / name).rows, target.race_id)[
            :, NAMES.index("nstart")
        ]
        for name, race in (("named", past), ("unnamed", unnamed), ("undecided", undecided))
    ]
    np.testing.assert_array_equal(starts[0][1:], starts[1][1:])
    np.testing.assert_array_equal(starts[0] - starts[2], np.ones(9))

    held = _read(
        world.replacing(target.with_entry(1, KettoNum="0000000000", KakuteiJyuni="01")),
        tmp_path / "target",
    ).held
    assert {item["race_id"]: item["reason"] for item in held} == {
        target.race_id: "quote_number_not_on_card"
    }


def test_a_race_without_any_named_horse_is_held_once(world: RawWorld, tmp_path: Path) -> None:
    target = world.race(TARGET_DAY)
    unnamed = replace(target, se=tuple({**row, "KettoNum": "0000000000"} for row in target.se))
    assert _read(world.replacing(unnamed), tmp_path).held == (
        {"race_id": target.race_id, "stage": "card", "reason": "card_missing"},
    )


def _published_until(world: RawWorld, lead: int) -> RawWorld:
    """Return the world without the publications later than ``lead`` minutes before the start."""

    def kept(race: RawRace) -> RawRace:
        start = datetime.strptime(race.race_id[:8] + str(race.ra["HassoTime"]), "%Y%m%d%H%M")
        last = (start - timedelta(minutes=lead)).strftime("%m%d%H%M")
        return replace(
            race,
            o1=tuple(row for row in race.o1 if str(row["HappyoTime"]) <= last),
            o2=tuple(row for row in race.o2 if str(row["HappyoTime"]) <= last),
        )

    return replace(world, races=tuple(kept(race) for race in world.races))


def test_a_quote_cutoff_equals_a_feed_without_the_later_publications(
    world: RawWorld, tmp_path: Path
) -> None:
    # Horse 3 is on sale ten minutes before the start and withdrawn five minutes before.
    target = world.race(TARGET_DAY)
    withdrawn = replace(
        target.with_entry(3, IJyoCD="1", KakuteiJyuni="00", Time="0000", Odds="0000"),
        o1=tuple(
            {**row, "OddsTansyoInfo2Odds": "****"} if index >= 6 else row
            for index, row in enumerate(target.o1)
        ),
    )
    changed = world.replacing(withdrawn)
    late = tmp_path / "late"
    late.mkdir()
    code, text, output = _build(changed, late, "--quote-cutoff-minutes", "10")
    assert code == 0, text
    identity = file_sha256(output / "manifest.json")
    actual = read_asof_features(output, manifest_sha256=identity, quote_cutoff_minutes=10)
    expected = _read(_published_until(changed, 10), tmp_path / "expected")
    normal = _read(changed, tmp_path / "normal")

    assert actual.manifest["quote_cutoff_minutes"] == 10
    assert actual.rows.equals(expected.rows)
    assert actual.races.equals(expected.races)
    column = {name: actual.rows[name].to_numpy() for name in ("mv_m10", "m5_lead", "qmv_30")}
    np.testing.assert_array_equal(column["mv_m10"], 0)
    np.testing.assert_array_equal(column["m5_lead"], 10)
    # The last quinella publication before the cutoff is 30 minutes old.
    np.testing.assert_array_equal(column["qmv_30"], 0)
    assert actual.rows["m5_tq"].equals(actual.rows["m30_tq"])
    assert len(_values(actual.rows, target.race_id)) == 9
    assert len(_values(normal.rows, target.race_id)) == 8
    # The stored quinella is the one 30 minutes before the start, and its clock is checked.
    frozen = read_asof_quinella(output, manifest_sha256=identity, quote_cutoff_minutes=10)
    age = pc.subtract(
        actual.races["scheduled_start_at"].cast(pa.int64()),
        frozen["quinella_published_at"].cast(pa.int64()),
    )
    assert set(age.to_pylist()) == {30 * 60_000_000}
    assert {len(odds) for odds in frozen["odds"].to_pylist()} == {28, 36}

    for reader in (
        read_asof_features,
        read_asof_labels,
        read_asof_quinella,
        read_asof_combination_results,
    ):
        with pytest.raises(ValueError, match="a quote cutoff of 10 minutes, not 5"):
            reader(output, manifest_sha256=identity)

    # A publication between the cutoff and freeze is late here, although freeze allows it.
    copy = _copy(output, tmp_path / "newer")
    _rewrite(
        copy,
        "races",
        _with_first("quote_published_at", lambda value: value + timedelta(minutes=1)),  # type: ignore[operator]
    )
    with pytest.raises(ValueError, match="published after the cutoff"):
        read_asof_features(
            copy, manifest_sha256=file_sha256(copy / "manifest.json"), quote_cutoff_minutes=10
        )
    # Seven minutes before the start is before freeze, but after this datamart's cutoff.
    copy = _copy(output, tmp_path / "newer-quinella")
    _rewrite(
        copy,
        "quinella",
        _with_first("quinella_published_at", lambda value: value + timedelta(minutes=23)),  # type: ignore[operator]
    )
    with pytest.raises(ValueError, match="quinella was published after the cutoff"):
        read_asof_quinella(
            copy, manifest_sha256=file_sha256(copy / "manifest.json"), quote_cutoff_minutes=10
        )


@pytest.mark.parametrize("late", ["o1", "o2"])
def test_the_builder_rejects_publications_after_its_cutoff(world: RawWorld, late: str) -> None:
    races, entries, workouts = decoded(world)
    builder = AsofDatamartBuilder(
        races,
        entries,
        workouts,
        unused=UnusedRaces((), (), 0),
        target_start=TARGET_DAY,
        target_end=TARGET_DAY,
        quote_cutoff_minutes=10,
    )
    target = world.race(TARGET_DAY)
    early = _published_until(RawWorld((target,), ()), 10).races[0]
    early = replace(early, **{late: getattr(target, late)})
    with pytest.raises(ValueError, match="publication after the quote cutoff"):
        builder.build_year(TARGET_DAY.year, *quotes(early), results([target]))


def test_late_results_outside_the_reach_of_every_target_are_not_counted(
    world: RawWorld, tmp_path: Path
) -> None:
    unreachable = world.race(TARGET_DAY).with_ra(headMakeDate="20050401")
    code, text, output = _build(
        world.replacing(unreachable), tmp_path, "--target-end", "2005-02-12"
    )
    assert code == 0, text
    identity = file_sha256(output / "manifest.json")
    history = read_asof_features(output, manifest_sha256=identity).manifest["history"]
    assert isinstance(history, dict)
    assert history["races_created_after_boundary"] == 0


def test_holds_follow_the_requested_years(tmp_path: Path, world: RawWorld) -> None:
    held = replace(world.race(TARGET_DAY), o1=())
    later = raw_race(
        date(2006, 1, 7),
        horses=[str(row["KettoNum"]) for row in held.se],
        finishes=range(1, 10),
        odds=[5.0] * 9,
    )
    root = tmp_path / "years"
    root.mkdir()
    code, text, output = _build(world.replacing(held, later), root, "--target-end", "2006-12-31")
    assert code == 0, text
    identity = file_sha256(output / "manifest.json")

    assert len(read_asof_features(output, manifest_sha256=identity).held) == 1
    only_2006 = read_asof_features(output, manifest_sha256=identity, years=[2006])
    assert only_2006.held == ()
    assert only_2006.races.num_rows == 1


def test_a_year_without_a_race_is_written_empty(world: RawWorld, tmp_path: Path) -> None:
    code, text, output = _build(world, tmp_path, "--target-end", "2006-01-03")
    assert code == 0, text
    identity = file_sha256(output / "manifest.json")
    for reader in (read_asof_quinella, read_asof_combination_results, read_asof_labels):
        assert reader(output, manifest_sha256=identity, years=[2006]).num_rows == 0
        assert reader(output, manifest_sha256=identity).num_rows > 0


def test_a_race_without_a_market_is_held_with_its_reason(world: RawWorld, tmp_path: Path) -> None:
    target = replace(world.race(TARGET_DAY), o1=())
    features = _read(world.replacing(target), tmp_path)

    assert features.held == (
        {"race_id": target.race_id, "stage": "freeze", "reason": "no_quote_before_freeze"},
    )
    assert target.race_id not in features.races["race_id"].to_pylist()


def test_values_follow_the_pinned_rule_version(published: tuple[Path, str]) -> None:
    """Fail when a formula changes; raise RULE_VERSION before updating the file."""
    path, identity = published
    rows = read_asof_features(path, manifest_sha256=identity, years=[2005]).rows
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))

    assert expected["contract_sha256"] == contract_sha256()
    assert list(expected["columns"]) == NAMES
    for name, (missing, mean, spread) in expected["columns"].items():
        values = rows[name].to_numpy().astype(np.float64)
        assert int(np.isnan(values).sum()) == missing, name
        assert np.nanmean(values) == pytest.approx(mean, rel=1e-4, abs=1e-6), name
        assert np.nanstd(values) == pytest.approx(spread, rel=1e-4, abs=1e-6), name


def test_feature_reader_never_opens_the_labels(
    world: RawWorld, published: tuple[Path, str], tmp_path: Path
) -> None:
    path, _ = published
    copy = _copy(path, tmp_path)
    (copy / "year=2005" / "labels.parquet").write_bytes(b"broken")
    identity = file_sha256(copy / "manifest.json")

    features = read_asof_features(copy, manifest_sha256=identity, columns=["m5_o", "kal_perf"])
    assert features.rows.column_names[3:] == ["m5_o", "kal_perf"]
    with pytest.raises(ValueError, match="labels differ"):
        read_asof_labels(copy, manifest_sha256=identity)


def test_odds_known_at_freeze_are_read_without_any_result(
    published: tuple[Path, str], tmp_path: Path
) -> None:
    copy = _copy(published[0], tmp_path)
    for name in ("labels", "combinations"):
        (copy / "year=2005" / f"{name}.parquet").write_bytes(b"broken")
    identity = file_sha256(copy / "manifest.json")

    assert read_asof_quinella(copy, manifest_sha256=identity).num_rows == 10
    assert read_asof_features(copy, manifest_sha256=identity).races.num_rows == 10
    with pytest.raises(ValueError, match="combinations differ"):
        read_asof_combination_results(copy, manifest_sha256=identity)


def _copy(path: Path, root: Path) -> Path:
    copy = root / "copy"
    for source in sorted(path.rglob("*")):
        if source.is_file():
            destination = copy / source.relative_to(path)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source.read_bytes())
    return copy


def _edit_manifest(copy: Path, change: Callable[[dict[str, object]], None]) -> None:
    manifest = json.loads((copy / "manifest.json").read_text(encoding="utf-8"))
    change(manifest)
    (copy / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


_FILES = {
    "rows": "part-0.parquet",
    "races": "races.parquet",
    "labels": "labels.parquet",
    "quinella": "quinella.parquet",
    "combinations": "combinations.parquet",
}


def _rewrite(copy: Path, kind: str, change: Callable[[pa.Table], pa.Table]) -> None:
    """Rewrite one file and pin it again, so that only the content check can fail."""
    path = copy / "year=2005" / _FILES[kind]
    table = change(pq.read_table(path))
    pq.write_table(table, path)

    def pin(manifest: dict[str, object]) -> None:
        partitions = manifest["partitions"]
        assert isinstance(partitions, list)
        partitions[0][kind] = {"sha256": file_sha256(path), "count": table.num_rows}

    _edit_manifest(copy, pin)


def _shifted_clocks(table: pa.Table) -> pa.Table:
    for name in ("scheduled_start_at", "freeze_at", "quote_published_at"):
        table = _with_first(name, lambda value: value - timedelta(days=1))(table)  # type: ignore[operator]
    return table


def _without_winners(table: pa.Table) -> pa.Table:
    field = table.schema.field("finish_position")
    kept = [None if value == 1 else value for value in table["finish_position"].to_pylist()]
    index = table.schema.get_field_index("finish_position")
    return table.set_column(index, field, pa.array(kept, field.type))


def _repeat_first_horse(table: pa.Table) -> pa.Table:
    second = table["horse_id"][1].as_py()
    return _with_first("horse_id", lambda _: second)(table)


def _with_first(name: str, value: Callable[[object], object]) -> Callable[[pa.Table], pa.Table]:
    """Change one column of the first row and keep the schema."""

    def change(table: pa.Table) -> pa.Table:
        values = table[name].to_pylist()
        values[0] = value(values[0])
        field = table.schema.field(name)
        return table.set_column(
            table.schema.get_field_index(name), field, pa.array(values, field.type)
        )

    return change


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        (lambda c: _edit_manifest(c, lambda m: m.update(format_version=1)), "unsupported as-of"),
        (lambda c: _edit_manifest(c, lambda m: m.update(format_version=2)), "unsupported as-of"),
        (
            lambda c: _edit_manifest(c, lambda m: m.update(quote_cutoff_minutes=10)),
            "a quote cutoff of 10 minutes, not 5",
        ),
        (
            lambda c: _edit_manifest(c, lambda m: m["rules"].update(rule_version="v0")),  # type: ignore[attr-defined]
            "unsupported as-of rule version",
        ),
        (
            lambda c: _edit_manifest(c, lambda m: m["rules"]["columns"].reverse()),  # type: ignore[index]
            "rules or columns differ",
        ),
        (lambda c: _edit_manifest(c, lambda m: m.update(extra=1)), "unsupported keys"),
        (
            lambda c: (c / "year=2005" / "races.parquet").write_bytes(b"x"),
            "races differ from the manifest",
        ),
        (lambda c: (c / "held_races.json").write_text("{}"), "held races differ"),
        (
            lambda c: _rewrite(
                c, "rows", lambda t: pa.concat_tables([t.slice(0, 1), t.slice(0, 84)])
            ),
            "rows do not match|horse numbers must increase",
        ),
        (
            lambda c: _rewrite(c, "rows", lambda t: t.select([*t.column_names[:3], *NAMES[::-1]])),
            "do not follow the format",
        ),
        (
            lambda c: _rewrite(c, "rows", _repeat_first_horse),
            "a horse appears twice",
        ),
        (
            lambda c: _rewrite(c, "races", _with_first("race_date", lambda _: date(2005, 2, 6))),
            "race date differs",
        ),
        (
            lambda c: _rewrite(c, "races", _with_first("card_size", lambda _: 3)),
            "more runners than its card",
        ),
        (
            lambda c: _rewrite(
                c,
                "races",
                _with_first("scheduled_start_at", lambda value: value + timedelta(minutes=1)),  # type: ignore[operator]
            ),
            "freeze must follow the fixed offset",
        ),
        (
            lambda c: _rewrite(
                c,
                "races",
                _with_first("quote_published_at", lambda value: value + timedelta(minutes=1)),  # type: ignore[operator]
            ),
            "published after the cutoff",
        ),
        (
            lambda c: _rewrite(c, "races", _shifted_clocks),
            "starts on another date",
        ),
        (
            lambda c: _rewrite(c, "rows", _with_first("m5_o", lambda _: float("inf"))),
            "a feature is infinite",
        ),
        (
            lambda c: _rewrite(c, "rows", _with_first("horse_number", lambda _: 0)),
            "a horse number is invalid",
        ),
        (
            lambda c: _edit_manifest(c, lambda m: m["target_period"].update(end="2006-03-05")),  # type: ignore[attr-defined]
            "do not cover the target period",
        ),
        (
            lambda c: _edit_manifest(c, lambda m: m["target_period"].update(start="2005-02-06")),  # type: ignore[attr-defined]
            "outside the target period",
        ),
    ],
)
def test_changed_datamarts_are_rejected(
    published: tuple[Path, str],
    tmp_path: Path,
    tamper: Callable[[Path], object],
    message: str,
) -> None:
    copy = _copy(published[0], tmp_path)
    tamper(copy)
    with pytest.raises(ValueError, match=message):
        read_asof_features(copy, manifest_sha256=file_sha256(copy / "manifest.json"))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t.take(pa.array(range(t.num_rows))[::-1]), "labels do not match rows"),
        (
            _with_first("label_usable_after", lambda value: value - timedelta(days=1)),  # type: ignore[operator]
            "wrong usable time",
        ),
        (_with_first("finish_position", lambda _: 99), "position is out of range"),
        (_without_winners, "a race has no winner"),
    ],
)
def test_changed_labels_are_rejected(
    published: tuple[Path, str],
    tmp_path: Path,
    change: Callable[[pa.Table], pa.Table],
    message: str,
) -> None:
    copy = _copy(published[0], tmp_path)
    _rewrite(copy, "labels", change)
    with pytest.raises(ValueError, match=message):
        read_asof_labels(copy, manifest_sha256=file_sha256(copy / "manifest.json"))


def _in_first_list(index: int, value: float | None) -> Callable[[object], object]:
    """Change one element of a list."""

    def change(values: object) -> object:
        assert isinstance(values, list)
        return [value if position == index else item for position, item in enumerate(values)]

    return change


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t.take(pa.array(range(t.num_rows))[::-1]), "do not match races"),
        (_with_first("odds", lambda odds: odds[:-1]), "one value per combination"),  # type: ignore[index]
        (_with_first("odds", _in_first_list(0, 0.0)), "odds hold an invalid value"),
        (_with_first("odds", _in_first_list(0, float("inf"))), "odds hold an invalid value"),
        (
            _with_first("quinella_published_at", lambda at: at + timedelta(minutes=1)),  # type: ignore[operator]
            "quinella was published after the cutoff",
        ),
        (_with_first("quinella_published_at", lambda _: None), "odds have no publication"),
    ],
)
def test_changed_quinella_odds_are_rejected(
    published: tuple[Path, str],
    tmp_path: Path,
    change: Callable[[pa.Table], pa.Table],
    message: str,
) -> None:
    copy = _copy(published[0], tmp_path)
    _rewrite(copy, "quinella", change)
    with pytest.raises(ValueError, match=message):
        read_asof_quinella(copy, manifest_sha256=file_sha256(copy / "manifest.json"))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t.take(pa.array(range(t.num_rows))[::-1]), "do not match races"),
        (_with_first("final_trio_odds", lambda odds: odds[:-1]), "one value per combination"),  # type: ignore[index]
        (_with_first("win_payouts", lambda paid: [*paid, 0.0]), "one value per combination"),  # type: ignore[misc]
        (_with_first("final_wide_low", _in_first_list(3, 9999.0)), "crossed bounds"),
        (_with_first("trio_payouts", _in_first_list(3, -1.0)), "hold an invalid value"),
        (_with_first("trio_payouts", _in_first_list(3, None)), "miss a payout"),
        (_with_first("win_payouts", lambda paid: [0.0 for _ in paid]), "paid no winner"),  # type: ignore[attr-defined]
        (_with_first("payout_status", lambda _: "special_payout"), "follow the payout status"),
        (_with_first("payout_status", lambda _: "other"), "payout status is unknown"),
        (_with_first("quinella_payouts", lambda _: None), "follow the payout status"),
    ],
)
def test_changed_combination_results_are_rejected(
    published: tuple[Path, str],
    tmp_path: Path,
    change: Callable[[pa.Table], pa.Table],
    message: str,
) -> None:
    copy = _copy(published[0], tmp_path)
    _rewrite(copy, "combinations", change)
    with pytest.raises(ValueError, match=message):
        read_asof_combination_results(copy, manifest_sha256=file_sha256(copy / "manifest.json"))


def test_readers_require_the_pinned_manifest_and_known_names(
    published: tuple[Path, str],
) -> None:
    path, identity = published
    with pytest.raises(ValueError, match="pinned SHA-256"):
        read_asof_features(path, manifest_sha256="0" * 64)
    with pytest.raises(ValueError, match="unique names of the contract"):
        read_asof_features(path, manifest_sha256=identity, columns=["finish_position"])
    with pytest.raises(ValueError, match="every requested year"):
        read_asof_features(path, manifest_sha256=identity, years=[2004])


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("--target-start", "2004-12-31", "must not be earlier than 2005-01-01"),
        ("--target-start", "2005-03-06", "must not be later than target_end"),
        ("--snapshot-id", "missing", "one fixed complete processed version"),
        ("--quote-cutoff-minutes", "4", "must be from 5 to 240"),
        ("--quote-cutoff-minutes", "241", "must be from 5 to 240"),
    ],
)
def test_invalid_requests_publish_nothing(
    world: RawWorld, tmp_path: Path, option: str, value: str, message: str
) -> None:
    code, text, output = _build(world, tmp_path, option, value)
    assert code == 1
    assert message in text
    assert not output.exists()


def test_a_period_without_a_usable_race_is_rejected(world: RawWorld, tmp_path: Path) -> None:
    code, text, output = _build(
        world, tmp_path, "--target-start", "2005-02-07", "--target-end", "2005-02-10"
    )
    assert code == 1
    assert "no central flat race with a final result" in text
    assert not output.exists()


def test_the_output_must_be_new_and_outside_the_processed_root(
    world: RawWorld, tmp_path: Path
) -> None:
    code, text, _ = _build(world, tmp_path, "--output", str(tmp_path / "processed" / "asof"))
    assert (code, "outside processed_root" in text) == (1, True)
    existing = tmp_path / "existing"
    existing.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    code, text, _ = _build(world, other, "--output", str(existing))
    assert (code, "output must be a new" in text) == (1, True)


@pytest.mark.parametrize(("error", "code"), [(RuntimeError("disk"), 1), (KeyboardInterrupt(), 130)])
def test_a_failure_during_the_build_leaves_no_staging(
    world: RawWorld, tmp_path: Path, error: BaseException, code: int
) -> None:
    with patch.object(AsofDatamartBuilder, "build_year", side_effect=error):
        actual, text, output = _build(world, tmp_path)
    assert actual == code, text
    assert not output.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["processed"]


@pytest.mark.parametrize(
    ("module", "forbidden"),
    [
        ("cli.asof_datamart", ["make_features.asof_history", "make_datamart", "pyarrow.dataset"]),
        ("make_datamart.tables.asof", ["models"]),
    ],
)
def test_imports_stay_light(module: str, forbidden: list[str]) -> None:
    script = (
        "import importlib, sys; importlib.import_module(sys.argv[1]); "
        "print(sorted(set(sys.argv[2:]) & set(sys.modules)))"
    )
    heavy = ["pandas", "lightgbm", "sklearn", "mlflow", "hydra"]
    result = subprocess.run(
        [sys.executable, "-c", script, module, *forbidden, *heavy],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "[]"
