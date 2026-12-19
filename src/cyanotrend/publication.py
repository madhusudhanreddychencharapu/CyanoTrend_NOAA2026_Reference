"""Scene ZIP publication. The combined CSV is no longer written here.

Publishing verifies a scene ZIP, moves it into its final folder and marks the scene done in the
ledger. `merge-scenes` (merge_scenes.py) later appends finished scenes to master_upd.csv.
A crash between moving the ZIP and marking the scene done leaves the scene 'publishing'; the next
run validates the same ZIP again and finishes the publication.
"""

from __future__ import annotations
import csv
import io
import json
import os
import zipfile
from pathlib import Path
from .common import digest, sync_dir
from .schema import COLUMNS, NASA_DETECTION_COLUMN, NASA_MEASUREMENT_COLUMNS


def validate_archive(path, scene_id, reference_id):
    with zipfile.ZipFile(path) as z:
        prefix = f"S3_OLCI_{scene_id}"
        metadata_member = f"{prefix}_METADATA.json"
        csv_member = f"{prefix}_ALL_INDEX_STATS.csv"
        raster_member = f"{prefix}_ALL_SCIENCE_300m_CF.nc"
        expected = {metadata_member, csv_member, raster_member}
        if set(z.namelist()) != expected or len(z.namelist()) != 3:
            raise ValueError("Scene ZIP must contain metadata, one statistics CSV and science NetCDF")
        if z.testzip():
            raise ValueError("Scene ZIP failed CRC verification")
        meta = json.loads(z.read(metadata_member))
        if meta["scene"]["id"] != scene_id or meta["reference_id"] != reference_id:
            raise ValueError("Scene ZIP identity does not match the queue")
        table = list(
            csv.DictReader(io.StringIO(z.read(csv_member).decode("utf-8")))
        )
        header = next(csv.reader(io.StringIO(z.read(csv_member).decode("utf-8"))))
        if header != COLUMNS:
            raise ValueError("Scene CSV schema mismatch")
        keys = set()
        for row in table:
            if row["scene_id"] != scene_id:
                raise ValueError("Unexpected scene/window identity in CSV")
            key = (row["scene_id"], row["Hylak_id"])
            if key in keys:
                raise ValueError("Duplicate lake row in scene CSV")
            keys.add(key)
        if len(table) != meta["statistics_rows"]:
            raise ValueError("CSV row count disagrees with metadata")
        comparison = meta["nasa_cyan_comparison"]["lake_results"]
        comparison_keys = [(scene_id, str(r["Hylak_id"])) for r in comparison]
        if len(comparison_keys) != len(keys) or set(comparison_keys) != keys:
            raise ValueError("NASA comparison rows do not match scene lake identities")
        lookup = {(scene_id, str(r["Hylak_id"])): r for r in comparison}
        for row in table:
            other = lookup[(row["scene_id"], row["Hylak_id"])]
            value = other[NASA_DETECTION_COLUMN]
            if row[NASA_DETECTION_COLUMN] != ("" if value is None else str(value)):
                raise ValueError("NASA detection count differs between statistics and metadata")
            measurements = [other[c] for c in NASA_MEASUREMENT_COLUMNS]
            if other["NASA_CYAN_coverage_status"] != "complete":
                if any(v is not None for v in measurements):
                    raise ValueError("Incomplete NASA coverage must have blank measurements")
            else:
                try:
                    counts = [int(other[c]) for c in NASA_MEASUREMENT_COLUMNS[1:]]
                    area = float(other[NASA_MEASUREMENT_COLUMNS[0]])
                except (ValueError, TypeError):
                    raise ValueError("Complete NASA coverage must have numeric measurements") from None
                import math
                if min(counts) < 0 or counts[0] != sum(counts[1:]) or not math.isfinite(area) or area < 0:
                    raise ValueError("NASA category counts/area are inconsistent")
        if z.getinfo(raster_member).file_size == 0:
            raise ValueError("Empty NetCDF member")
        for member in (csv_member, raster_member):
            import hashlib

            h = hashlib.sha256()
            with z.open(member) as f:
                for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
                    h.update(chunk)
            if h.hexdigest() != meta["sha256"][member]:
                raise ValueError(f"Checksum mismatch: {member}")
    return meta, table


class Publisher:
    """Publishes one verified scene ZIP. It never writes master.csv or a backup of it."""

    def __init__(self, workspace, ledger):
        self.ws = workspace
        self.ledger = ledger
        self.legacy_journal = workspace.output / ".publication.json"

    def initialize(self):
        if self.legacy_journal.exists():
            # Written only by the older master-rewrite publisher. Replaying it would rewrite master.csv,
            # so refuse and let a person decide how to finish that publication.
            raise RuntimeError(
                "Legacy master publication journal .publication.json is present; "
                "finish or remove it by hand before publishing"
            )

    def publish(self, scene, reference_id, candidate):
        self.initialize()
        sid = scene["id"]
        record = self.ledger.scene(sid)
        # The first queued plan owns the files, even when another state reuses this scene.
        scene = json.loads(record["scene_json"])
        final = self.ws.archive(scene)
        if record["status"] == "done":
            if not final.exists() or digest(final) != record["archive_sha256"]:
                raise RuntimeError("Completed scene archive changed or is missing")
            return
        meta, rows = validate_archive(candidate, sid, reference_id)
        final.parent.mkdir(parents=True, exist_ok=True)
        if Path(candidate) != final:
            # Worker already writes candidate on output filesystem, so rename is atomic.
            os.replace(candidate, final)
            sync_dir(final.parent)
        self.ledger.update(sid, status="publishing", stage="archive", archive=str(final))
        # If the process stops before this line, the scene stays 'publishing' and reconcile()
        # validates the archive again on the next run.
        self.ledger.update(
            sid,
            status="done",
            stage="complete",
            error=None,
            archive=str(final),
            archive_sha256=digest(final),
            rows=len(rows),
        )
