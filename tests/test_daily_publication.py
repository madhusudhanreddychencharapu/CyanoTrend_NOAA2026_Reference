"""Per-state daily publication: no combined file is written, and an interrupted publication recovers."""
import csv
from datetime import date
import json
import os
from unittest.mock import patch

import pytest

from cyanotrend.common import Workspace, daily_file_prefix
from cyanotrend.daily.merge import CSV_COLUMNS, _write_csv
from cyanotrend.daily.publication import DailyPublisher


def row(day, lid, value=1):
    return {"date_solar": day.isoformat(), "Hylak_id": lid,
            "CI_cyano_detectable_cells": value}


def read(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def publish(publisher, day, rows, state="Michigan"):
    staging = publisher.stage()
    relative = f"USA/{state}/{day.year:04d}/{day.month:02d}/{day.day:02d}"
    files = {}
    for suffix in ("lakes.csv", "grid.nc", "manifest.json"):
        name = f"{day.isoformat()}_{state}_USA_{suffix}"
        path = staging / name
        if suffix == "lakes.csv":
            _write_csv(path, rows)
        else:
            path.write_text(repr(rows))  # Publication fixtures; no numerical processing here.
        files[f"{relative}/{name}"] = path
    publisher.publish(day, rows, files, staging)
    return publisher.root / relative


@pytest.fixture
def publisher(tmp_path):
    ws = Workspace.create(tmp_path / "out")
    p = DailyPublisher(ws, CSV_COLUMNS)
    p.initialize()
    return p


def test_publish_writes_state_files_and_no_combined_daily_file(publisher):
    day = date(2024, 8, 14)
    folder = publish(publisher, day, [row(day, 1)])
    assert read(folder / f"{day}_Michigan_USA_lakes.csv")[0]["Hylak_id"] == "1"
    for name in ("master_merged_daily.csv", "master_merged_daily_backup.csv", "master_merged_daily_upd.csv"):
        assert not (publisher.root / name).exists()


def test_same_date_rerun_replaces_that_states_files(publisher):
    day = date(2024, 8, 14)
    publish(publisher, day, [row(day, 1)])
    folder = publish(publisher, day, [row(day, 1, 9)])
    assert read(folder / f"{day}_Michigan_USA_lakes.csv")[0]["CI_cyano_detectable_cells"] == "9"


@pytest.mark.parametrize("when", ["grid", "lakes"])
def test_crash_recovery_finishes_the_state_files(publisher, when):
    day = date(2024, 8, 14)
    folder = publish(publisher, day, [row(day, 1)])
    original = os.replace

    def crash(source, target):
        target = str(target)
        if when == "grid" and target == str(folder / f"{day}_Michigan_USA_grid.nc"):
            raise OSError("interrupted state grid publication")
        if when == "lakes" and target == str(folder / f"{day}_Michigan_USA_lakes.csv"):
            raise OSError("interrupted state lakes publication")
        return original(source, target)

    with patch("cyanotrend.daily.publication.os.replace", side_effect=crash):
        with pytest.raises(OSError, match="interrupted"):
            publish(publisher, day, [row(day, 1, 9)])
    assert publisher.journal.exists()
    publisher.recover()
    assert read(folder / f"{day}_Michigan_USA_lakes.csv")[0]["CI_cyano_detectable_cells"] == "9"
    assert not publisher.journal.exists()
    publisher.recover()  # a second recovery changes nothing
    assert read(folder / f"{day}_Michigan_USA_lakes.csv")[0]["CI_cyano_detectable_cells"] == "9"
    assert not (publisher.root / "master_merged_daily.csv").exists()


def test_legacy_daily_files_are_untouched_and_stale_new_state_files_are_removed(publisher):
    day = date(2024, 8, 14)
    legacy = publisher.root / "USA/2024/08/2024-08-14/daily_lakes.csv"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("legacy output must stay intact")
    first = publish(publisher, day, [row(day, 1)])
    second = publish(publisher, day, [row(day, 2)], state="Wisconsin")
    assert legacy.read_text() == "legacy output must stay intact"
    assert not list(first.glob(f"{day}_*"))
    assert read(second / f"{day}_Wisconsin_USA_lakes.csv")[0]["Hylak_id"] == "2"


def test_duplicate_or_wrong_date_rows_are_refused_before_anything_is_written(publisher):
    day = date(2024, 8, 14)
    folder = publish(publisher, day, [row(day, 1)])
    before = read(folder / f"{day}_Michigan_USA_lakes.csv")
    with pytest.raises(ValueError, match="duplicate"):
        publish(publisher, day, [row(day, 1), row(day, 1)])
    with pytest.raises(ValueError, match="wrong date"):
        publish(publisher, day, [row(date(2024, 8, 15), 1)])
    assert read(folder / f"{day}_Michigan_USA_lakes.csv") == before
    assert not publisher.journal.exists()


def test_recovery_refuses_a_legacy_master_journal(publisher):
    publisher.root.mkdir(parents=True, exist_ok=True)
    publisher.journal.write_text(json.dumps({
        "date_solar": "2024-08-14", "remove": [], "staging": "x",
        "files": [{"target": "master_merged_daily.csv", "source": "x", "sha256": "0"}]}))
    with pytest.raises(RuntimeError, match="Legacy daily-master"):
        publisher.recover()
    assert publisher.journal.exists()


def test_daily_file_names_carry_date_state_and_country():
    assert daily_file_prefix(date(2025, 7, 2), "USA", "California") == "2025-07-02_California_USA"
    assert daily_file_prefix(date(2025, 7, 2), "USA", "New York") == "2025-07-02_New_York_USA"
    assert daily_file_prefix(date(2024, 8, 14), "CAN", "Ontario") == "2024-08-14_Ontario_CAN"
