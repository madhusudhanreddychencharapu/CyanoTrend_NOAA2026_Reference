"""Publication never writes the combined CSVs. Only merge-scenes and merge-daily build them."""
import datetime as dt
import tempfile
from pathlib import Path
import unittest

from cyanotrend.cli import verify
from cyanotrend.common import Workspace
from cyanotrend.daily.merge import CSV_COLUMNS
from cyanotrend.daily.publication import DailyPublisher


class NoMasterWrites(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ws = Workspace.create(root / "out", root / "refs", root / "scratch", root / "ocssw")
        self.ws.ensure()
        self.root = self.ws.output / "daily"

    def tearDown(self):
        self.temp.cleanup()

    def test_daily_publish_writes_state_files_and_no_combined_daily_file(self):
        day = dt.date(2025, 7, 2)
        publisher = DailyPublisher(self.ws, CSV_COLUMNS)
        staging = publisher.stage()
        source = staging / "bundle.zip"
        source.write_bytes(b"synthetic daily bundle")
        target = "USA/Michigan/2025/07/02/2025-07-02_Michigan_USA_daily.zip"
        publisher.publish(day, [{"date_solar": "2025-07-02", "Hylak_id": 1}], {target: source}, staging)
        self.assertTrue((self.root / target).is_file())
        self.assertFalse((self.root / "master_merged_daily.csv").exists())
        self.assertFalse((self.root / "master_merged_daily_backup.csv").exists())

    def test_verify_is_clean_before_any_merge_and_creates_no_master(self):
        result = verify(self.ws)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["not_yet_merged"], [])
        self.assertFalse((self.ws.output / "master.csv").exists())


if __name__ == "__main__":
    unittest.main()
