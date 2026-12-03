from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

import geopandas as gpd
import pandas as pd
from shapely.geometry import Point

from cyanotrend import nasa_cyan, references, service
from cyanotrend.common import Workspace
from cyanotrend.ledger import Ledger


def _lakes(points):
    return gpd.GeoDataFrame(
        {"Hylak_id": list(range(1, len(points) + 1)), "latitude": [p[1] for p in points],
         "longitude": [p[0] for p in points]},
        geometry=[Point(x, y).buffer(0.01) for x, y in points],
        crs=4326,
    )


def _plan(scene_count):
    scenes = [
        {
            "id": str(uuid.uuid4()),
            "name": f"S3A_TEST_{i}",
            "start": "2024-01-01T00:00:00Z",
            "output_region": {"country": "USA", "state_id": "MI", "state_name": "Michigan"},
        }
        for i in range(scene_count)
    ]
    return {"id": "p", "created": "now", "reference_id": "ref", "selection": {}, "scenes": scenes}


class LakeTableCache(unittest.TestCase):
    def test_second_read_comes_from_disk_and_matches_fresh_build(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Workspace.create(Path(td) / "out", Path(td) / "refs", Path(td) / "scratch", Path(td) / "ocssw")
            ws.ensure()
            fresh = _lakes([(-93.6, 42.0), (-79.0, 45.0)])
            with patch("cyanotrend.references.manifest", return_value={"reference_id": "a" * 64}), patch(
                "cyanotrend.references.load_lakes", return_value=fresh
            ) as build:
                first = references.load_lakes_cached(ws, region="WORLD")
                second = references.load_lakes_cached(ws, region="WORLD")
            self.assertEqual(build.call_count, 1)
            pd.testing.assert_frame_equal(first, fresh)
            pd.testing.assert_frame_equal(second, fresh)
            self.assertTrue((ws.references / "lake_tables" / ("a" * 16 + "_WORLD.pkl")).is_file())

    def test_corrupt_cache_file_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Workspace.create(Path(td) / "out", Path(td) / "refs", Path(td) / "scratch", Path(td) / "ocssw")
            ws.ensure()
            folder = ws.references / "lake_tables"
            folder.mkdir(parents=True)
            (folder / ("b" * 16 + "_WORLD.pkl")).write_bytes(b"not a pickle")
            fresh = _lakes([(-93.6, 42.0)])
            with patch("cyanotrend.references.manifest", return_value={"reference_id": "b" * 64}), patch(
                "cyanotrend.references.load_lakes", return_value=fresh
            ):
                result = references.load_lakes_cached(ws, region="WORLD")
            pd.testing.assert_frame_equal(result, fresh)


class NasaFootprint(unittest.TestCase):
    def test_gate_is_true_for_conus_and_alaska_and_false_far_away(self):
        self.assertTrue(nasa_cyan.lakes_in_nasa_footprint(_lakes([(-93.6, 42.0)])))
        self.assertTrue(nasa_cyan.lakes_in_nasa_footprint(_lakes([(-150.0, 64.0)])))
        self.assertTrue(nasa_cyan.lakes_in_nasa_footprint(_lakes([(179.0, 52.0)])))
        self.assertFalse(nasa_cyan.lakes_in_nasa_footprint(_lakes([(-99.1, 19.4)])))  # Mexico City
        self.assertFalse(nasa_cyan.lakes_in_nasa_footprint(_lakes([(10.0, 50.0)])))  # Europe
        self.assertFalse(nasa_cyan.lakes_in_nasa_footprint(_lakes([(-47.0, -15.0)])))  # Brazil

    def test_no_catalogue_request_and_same_unavailable_fields_when_skipped(self):
        lakes = _lakes([(-99.1, 19.4), (10.0, 50.0)])
        stamp = "2024-01-01T00:00:00Z"
        with patch.object(nasa_cyan, "discover_tiles", side_effect=AssertionError("must not query")):
            nasa, meta = nasa_cyan.measure_daily(lakes, stamp, None, discover=False)
        self.assertEqual(set(nasa.NASA_CYAN_coverage_status), {"unavailable"})
        self.assertEqual(
            set(nasa.NASA_CYAN_status_reason),
            {"No daily NASA coverage available for this lake"},
        )
        self.assertTrue(nasa["NASA_CI_Cyano_detectable_cells"].isna().all())


class PrefetchOrder(unittest.TestCase):
    def test_queued_lists_exactly_what_claim_takes_next(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger = Ledger(root / "ops.sqlite3")
            plan = _plan(4)
            ledger.enqueue(plan, root / "p.json")
            listed = [row["id"] for row in ledger.queued(4)]
            self.assertEqual(len(listed), 4)
            taken = []
            while True:
                job = ledger.claim()
                if not job:
                    break
                taken.append(job["id"])
            self.assertEqual(listed, taken)

    def test_prefetch_runs_once_per_scene_and_failure_is_not_fatal(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger = Ledger(root / "ops.sqlite3")
            plan = _plan(3)
            ledger.enqueue(plan, root / "p.json")
            calls = []

            def download(sid, scene):
                self.assertEqual(sid, scene["id"])
                calls.append(scene["id"])
                if scene["name"].endswith("_1"):
                    raise OSError("network")

            prefetcher = service.Prefetcher(3, download)
            prefetcher.top_up(ledger)
            prefetcher.top_up(ledger)  # second call must not download again
            for scene in plan["scenes"]:
                prefetcher.wait(scene["id"])  # the failing one only prints
            prefetcher.close()
            self.assertEqual(sorted(calls), sorted(s["id"] for s in plan["scenes"]))


class PrefetchFolders(unittest.TestCase):
    def test_prefetch_stages_into_the_scene_folders_the_worker_uses(self):
        import os as _os

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = Workspace.create(root / "out", root / "refs", root / "scratch", root / "ocssw")
            sid = str(uuid.uuid4())
            scene = {"id": sid, "name": "S3A_TEST_0"}
            with patch("cyanotrend.core.staging.stage_scene_efficient", return_value=(None, root / "x.SEN3", "s3_direct")) as stage, patch.dict(
                _os.environ, {"CDSE_USERNAME": "fixture", "CDSE_PASSWORD": "fixture"}
            ):
                service._download(ws, sid, scene)
            scratch = ws.scratch / sid
            kwargs = stage.call_args.kwargs
            self.assertEqual(kwargs["raw_dir"], scratch / "raw")
            self.assertEqual(kwargs["staging_dir"], scratch / "staging")
            self.assertEqual(kwargs["export_dir"], scratch / "provenance")


class PinnedWorkers(unittest.TestCase):
    def test_core_list_accepts_ranges_and_lists(self):
        import argparse
        import os as _os

        from cyanotrend import cli

        with patch.object(_os, "cpu_count", return_value=128):
            self.assertEqual(cli.core_list("0-3,8,10-11"), [0, 1, 2, 3, 8, 10, 11])
            with self.assertRaises(argparse.ArgumentTypeError):
                cli.core_list("20-5")
            with self.assertRaises(argparse.ArgumentTypeError):
                cli.core_list("200")

    def test_pin_command_wraps_worker_on_one_core(self):
        self.assertEqual(
            service.pin_command(["python3", "-m", "x"], 7),
            ["taskset", "-c", "7", "python3", "-m", "x"],
        )

    def test_more_workers_than_cores_is_refused_before_any_work(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = Workspace.create(root / "out", root / "refs", root / "scratch", root / "ocssw")
            with self.assertRaisesRegex(ValueError, "must not exceed reserved cores"):
                service.serve(ws, workers=3, cores=[4, 5], once=True)

    @unittest.skipUnless(__import__("shutil").which("taskset"), "needs taskset")
    def test_each_worker_runs_on_one_reserved_core(self):
        import os as _os
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = Workspace.create(root / "out", root / "refs", root / "scratch", root / "ocssw")
            ws.ensure()
            ledger = Ledger(ws.db)
            plan = _plan(6)
            ledger.enqueue(plan, root / "p.json")
            seen = []
            original = subprocess.Popen

            def launch(command, **kw):
                self.assertEqual(command[0], "taskset")
                seen.append(int(command[2]))
                worker_args = command[3:]
                return original(
                    [sys.executable, str(Path(__file__).with_name("fake_worker.py")), *worker_args[3:]],
                    **kw,
                )

            with patch("cyanotrend.preflight.check", return_value={"ok": True}), patch(
                "cyanotrend.service.import_plans"
            ), patch("cyanotrend.service.subprocess.Popen", side_effect=launch), patch.dict(
                _os.environ, {"CDSE_USERNAME": "fixture", "CDSE_PASSWORD": "fixture"}
            ):
                result = service.serve(ws, workers=2, once=True, poll_seconds=0.02, cores=[4, 5])
            self.assertEqual(result["counts"], {"done": 6})
            self.assertEqual(len(seen), 6)
            self.assertTrue(set(seen) <= {4, 5})


class ServeWithPrefetch(unittest.TestCase):
    def test_each_scene_is_downloaded_once_and_all_complete(self):
        import os as _os
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = Workspace.create(root / "out", root / "refs", root / "scratch", root / "ocssw")
            ws.ensure()
            ledger = Ledger(ws.db)
            plan = _plan(6)
            ledger.enqueue(plan, root / "p.json")
            downloads = []
            original = subprocess.Popen

            def launch(command, **kw):
                return original(
                    [sys.executable, str(Path(__file__).with_name("fake_worker.py")), *command[3:]],
                    **kw,
                )

            def fake_download(workspace, sid, scene):
                self.assertEqual(sid, scene["id"])
                downloads.append(sid)

            with patch("cyanotrend.preflight.check", return_value={"ok": True}), patch(
                "cyanotrend.service.import_plans"
            ), patch("cyanotrend.service.subprocess.Popen", side_effect=launch), patch(
                "cyanotrend.service._download", side_effect=fake_download
            ), patch.dict(_os.environ, {"CDSE_USERNAME": "fixture", "CDSE_PASSWORD": "fixture"}):
                result = service.serve(ws, workers=3, once=True, poll_seconds=0.02, prefetch=True)
            self.assertEqual(result["counts"], {"done": 6})
            self.assertEqual(sorted(downloads), sorted(s["id"] for s in plan["scenes"]))


if __name__ == "__main__":
    unittest.main()
