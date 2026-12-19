"""Tests for merge_daily.py: new daily ZIPs are appended to master_merged_daily_upd.csv, once."""

import csv
import io
from pathlib import Path
import tempfile
import unittest
import zipfile

from cyanotrend import merge_daily
from cyanotrend.common import Workspace
from cyanotrend.daily.merge import CSV_COLUMNS


class DailyMerge(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ws = Workspace.create(root / "out", root / "refs", root / "scratch", root / "ocssw")
        self.ws.ensure()

    def tearDown(self):
        self.temp.cleanup()

    def daily_root(self):
        return self.ws.output / "daily"

    def make_bundle(self, name, lake_ids, folder="USA/Michigan/2025/07/02"):
        """A daily ZIP with one lakes CSV inside, the same layout the daily publisher writes."""
        path = self.daily_root() / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for lake in lake_ids:
            writer.writerow({c: ("2025-07-02" if c == "date_solar" else str(lake) if c == "Hylak_id" else "0")
                             for c in CSV_COLUMNS})
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(name.replace("_daily.zip", "_lakes.csv"), buffer.getvalue())
        return path

    def data_rows(self):
        with (self.daily_root() / "master_merged_daily_upd.csv").open(newline="") as f:
            return list(csv.reader(f))[1:]

    def test_new_zips_are_appended_and_pending_files_are_ignored(self):
        self.make_bundle("2025-07-02_Michigan_USA_daily.zip", [101, 102])
        first = merge_daily.merge(self.ws)
        self.assertEqual((first["files_added"], first["rows_added"]), (1, 2))

        self.make_bundle("2025-07-02_Wisconsin_USA_daily.zip", [202], folder="USA/Wisconsin/2025/07/02")
        self.make_bundle("2025-07-03_Michigan_USA_daily.zip", [103], folder=".pending/abc/USA/Michigan/2025/07/03")
        second = merge_daily.merge(self.ws)
        self.assertEqual((second["files_added"], second["rows_added"]), (1, 1))
        self.assertEqual(len(self.data_rows()), 3)

    def test_a_zip_changed_after_it_was_merged_is_reported_not_added_again(self):
        self.make_bundle("2025-07-02_Michigan_USA_daily.zip", [101, 102])
        merge_daily.merge(self.ws)
        self.make_bundle("2025-07-02_Michigan_USA_daily.zip", [101, 102, 104])  # rewritten: size changed
        result = merge_daily.merge(self.ws)
        self.assertEqual(result["files_added"], 0)
        self.assertEqual(len(result["changed_not_added"]), 1)
        self.assertEqual(len(self.data_rows()), 2)

    def test_a_bundle_with_the_wrong_header_is_skipped(self):
        path = self.make_bundle("2025-07-02_Michigan_USA_daily.zip", [101])
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("2025-07-02_Michigan_USA_lakes.csv", "wrong,header\r\n1,2\r\n")
        result = merge_daily.merge(self.ws)
        self.assertEqual(result["files_added"], 0)
        self.assertEqual(result["skipped"][0]["reason"], "Daily lakes CSV schema mismatch")


if __name__ == "__main__":
    unittest.main()
