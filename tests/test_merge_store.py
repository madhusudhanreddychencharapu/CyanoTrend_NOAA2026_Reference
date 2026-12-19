"""Tests for merge_store.py: the append-only CSV rules shared by merge-scenes and merge-daily.

Each test builds its own small CSV and record in a temporary folder, so nothing real is touched.
"""

import json
from pathlib import Path
import tempfile
import unittest

from cyanotrend import merge_store

COLUMNS = ["scene_id", "Hylak_id"]


class MergeStore(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.csv = self.folder / "data.csv"
        self.record = self.folder / "data_record.json"

    def tearDown(self):
        self.temp.cleanup()

    def append_rows(self, rows):
        """Append rows the same way the merge commands do, then save a record of the new length."""
        state = merge_store.prepare(self.csv, self.record, COLUMNS)
        with merge_store.appender(self.csv) as writer:
            writer.writerows(rows)
        size = self.csv.stat().st_size
        state["bytes"] = size
        state["rows"] += len(rows)
        merge_store.save(self.record, state)

    def test_a_new_csv_holds_only_the_header(self):
        state = merge_store.prepare(self.csv, self.record, COLUMNS)
        self.assertEqual(self.csv.read_bytes(), b"scene_id,Hylak_id\r\n")
        self.assertEqual(state["bytes"], self.csv.stat().st_size)
        self.assertEqual(state["items"], [])

    def test_rows_are_added_at_the_end_and_old_bytes_stay_the_same(self):
        self.append_rows([["a", "1"]])
        first = self.csv.read_bytes()
        self.append_rows([["b", "2"]])
        self.assertTrue(self.csv.read_bytes().startswith(first))
        self.assertEqual(json.loads(self.record.read_text())["rows"], 2)

    def test_bytes_written_after_the_record_are_cut_off(self):
        self.append_rows([["a", "1"]])
        clean = self.csv.read_bytes()
        with self.csv.open("ab") as f:
            f.write(b"half,written")  # what a crashed run could leave behind
        merge_store.prepare(self.csv, self.record, COLUMNS)
        self.assertEqual(self.csv.read_bytes(), clean)

    def test_a_csv_shorter_than_its_record_is_refused_and_not_changed(self):
        self.append_rows([["a", "1"]])
        with self.csv.open("r+b") as f:
            f.truncate(self.csv.stat().st_size - 3)
        damaged = self.csv.read_bytes()
        with self.assertRaises(RuntimeError):
            merge_store.prepare(self.csv, self.record, COLUMNS)
        self.assertEqual(self.csv.read_bytes(), damaged)

    def test_a_csv_with_data_but_no_record_is_refused(self):
        self.csv.write_text("scene_id,Hylak_id\r\nx,1\r\n")
        with self.assertRaises(RuntimeError):
            merge_store.prepare(self.csv, self.record, COLUMNS)

    def test_a_record_with_other_columns_is_refused(self):
        self.append_rows([["a", "1"]])
        with self.assertRaises(RuntimeError):
            merge_store.prepare(self.csv, self.record, ["other", "columns"])


if __name__ == "__main__":
    unittest.main()
