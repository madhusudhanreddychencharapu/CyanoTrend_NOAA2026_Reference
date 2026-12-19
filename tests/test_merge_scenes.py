"""Tests for merge_scenes.py: finished scenes are appended to master_upd.csv once, never rewritten."""

import csv
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import uuid
import zipfile

from cyanotrend import merge_scenes
from cyanotrend.common import Workspace, digest
from cyanotrend.ledger import Ledger
from cyanotrend.schema import COLUMNS


class SceneMerge(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ws = Workspace.create(root / "out", root / "refs", root / "scratch", root / "ocssw")
        self.ws.ensure()
        self.ledger = Ledger(self.ws.db)

    def tearDown(self):
        self.temp.cleanup()

    def csv_path(self):
        return self.ws.output / "master_upd.csv"

    def data_rows(self):
        with self.csv_path().open(newline="") as f:
            return list(csv.reader(f))[1:]

    def make_scene(self):
        """A fake scene in the ledger with a real ZIP holding a valid statistics CSV."""
        scene = {"id": str(uuid.uuid4()), "start": "2024-08-14T12:00:00Z", "name": "S3A_TEST",
                 "output_region": {"country": "USA", "state_id": "one", "state_name": "One"},
                 "regions": [{"country": "USA", "state_id": "one", "state_name": "One"}]}
        plan = {"id": str(uuid.uuid4()), "created": "now", "reference_id": "ref", "selection": {},
                "scenes": [scene]}
        self.ledger.enqueue(plan, self.ws.output / "plans" / f"{plan['id']}.json")

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=COLUMNS)
        writer.writeheader()
        for lake in (1, 2):
            writer.writerow({"scene_id": scene["id"], "Hylak_id": lake})
        archive = self.ws.archive(scene)
        archive.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(f"S3_OLCI_{scene['id']}_ALL_INDEX_STATS.csv", buffer.getvalue())
        self.ledger.update(scene["id"], status="done", stage="complete", archive=str(archive),
                           archive_sha256=digest(archive), rows=2)
        return scene, archive

    def test_appends_only_new_scenes_and_never_rewrites_old_rows(self):
        self.make_scene()
        self.make_scene()
        first = merge_scenes.merge(self.ws)
        self.assertEqual((first["scenes_added"], first["rows_added"]), (2, 4))
        before = self.csv_path().read_bytes()

        self.make_scene()
        second = merge_scenes.merge(self.ws)
        self.assertEqual((second["scenes_added"], second["rows_added"]), (1, 2))
        self.assertTrue(self.csv_path().read_bytes().startswith(before))
        self.assertEqual(len(self.data_rows()), 6)

        before_third = self.csv_path().read_bytes()
        third = merge_scenes.merge(self.ws)
        self.assertEqual(third["scenes_added"], 0)
        self.assertEqual(self.csv_path().read_bytes(), before_third)

    def test_header_is_the_scene_schema_and_record_matches_the_file(self):
        self.make_scene()
        merge_scenes.merge(self.ws)
        with self.csv_path().open(newline="") as f:
            self.assertEqual(next(csv.reader(f)), COLUMNS)
        record = json.loads((self.ws.output / "master_upd_record.json").read_text())
        self.assertEqual(record["rows"], 2)
        self.assertEqual(record["bytes"], self.csv_path().stat().st_size)

    def test_bytes_after_the_recorded_length_are_cut_before_appending(self):
        self.make_scene()
        merge_scenes.merge(self.ws)
        clean = self.csv_path().read_bytes()
        with self.csv_path().open("ab") as f:
            f.write(b"half-written,row")
        self.make_scene()
        merge_scenes.merge(self.ws)
        self.assertTrue(self.csv_path().read_bytes().startswith(clean))
        self.assertNotIn(b"half-written", self.csv_path().read_bytes())
        self.assertEqual(len(self.data_rows()), 4)

    def test_a_missing_archive_is_skipped_and_added_when_it_returns(self):
        scene, archive = self.make_scene()
        hidden = archive.with_suffix(".moved")
        archive.rename(hidden)
        result = merge_scenes.merge(self.ws)
        self.assertEqual(result["scenes_added"], 0)
        self.assertEqual(result["skipped"][0]["id"], scene["id"])
        hidden.rename(archive)
        result = merge_scenes.merge(self.ws)
        self.assertEqual((result["scenes_added"], result["rows_added"]), (1, 2))

    def test_checksum_is_checked_only_when_asked(self):
        scene, _ = self.make_scene()
        self.ledger.update(scene["id"], archive_sha256="0" * 64)
        self.assertEqual(merge_scenes.merge(self.ws)["scenes_added"], 1)

        other, _ = self.make_scene()
        self.ledger.update(other["id"], archive_sha256="0" * 64)
        checked = merge_scenes.merge(self.ws, check_checksums=True)
        self.assertEqual(checked["scenes_added"], 0)
        self.assertEqual(checked["skipped"][0]["reason"], "archive checksum differs from ledger")


if __name__ == "__main__":
    unittest.main()
