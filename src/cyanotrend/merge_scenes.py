"""Append finished scenes to master_upd.csv. The file is never rewritten and no backup is made.

Each finished scene's ZIP holds its statistics CSV. The ledger holds the archive path, the archive
checksum and the row count. This command appends the rows of every done scene that is not yet listed in
master_upd_record.json, then saves that record. Rows already in the CSV are never read again.

A second run while one is active is refused by a lock.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path
import zipfile

from .common import digest, file_lock
from .ledger import Ledger
from .schema import COLUMNS
from . import merge_store

CSV_NAME = "master_upd.csv"
RECORD_NAME = "master_upd_record.json"
LOCK_NAME = ".merge-scenes.lock"
NO_ARCHIVE_STAGES = {"complete_no_native"}


def read_scene_rows(archive, scene_id):
    """Rows of one scene's statistics CSV, checked for header, scene id and duplicate lakes."""
    member = f"S3_OLCI_{scene_id}_ALL_INDEX_STATS.csv"
    with zipfile.ZipFile(archive) as z:
        text = z.read(member).decode("utf-8")
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header != COLUMNS:
        raise ValueError("Scene CSV schema mismatch")
    scene_column = COLUMNS.index("scene_id")
    lake_column = COLUMNS.index("Hylak_id")
    rows, lakes = [], set()
    for row in reader:
        if not row:
            continue
        if len(row) != len(COLUMNS) or row[scene_column] != scene_id:
            raise ValueError("Unexpected row shape or scene id in scene CSV")
        if row[lake_column] in lakes:
            raise ValueError("Duplicate lake row in scene CSV")
        lakes.add(row[lake_column])
        rows.append(row)
    return rows


def merge(workspace, check_checksums=False):
    """Append every done scene not yet in the record. Returns a summary dict."""
    out = workspace.output
    csv_path, record_path = out / CSV_NAME, out / RECORD_NAME
    ledger = Ledger(workspace.db)
    with file_lock(out / LOCK_NAME, blocking=False):
        record = merge_store.prepare(csv_path, record_path, COLUMNS)
        listed = {item["id"] for item in record["items"]}
        pending = [row for row in ledger.rows("done") if row["id"] not in listed]
        added, skipped, rows_added = [], [], 0
        with merge_store.appender(csv_path) as writer:
            for row in pending:
                sid = row["id"]
                if row["stage"] in NO_ARCHIVE_STAGES:
                    added.append({"id": sid, "rows": 0})  # finished with no lakes; nothing to write
                    continue
                archive = Path(row["archive"] or "")
                if not archive.is_file():
                    skipped.append({"id": sid, "reason": "archive missing"})
                    continue
                if check_checksums and digest(archive) != row["archive_sha256"]:
                    skipped.append({"id": sid, "reason": "archive checksum differs from ledger"})
                    continue
                try:
                    rows = read_scene_rows(archive, sid)
                except (ValueError, KeyError, OSError, zipfile.BadZipFile, UnicodeDecodeError) as exc:
                    skipped.append({"id": sid, "reason": str(exc)})
                    continue
                if len(rows) != int(row["rows"] or 0):
                    skipped.append({"id": sid, "reason": "row count differs from ledger"})
                    continue
                writer.writerows(rows)
                added.append({"id": sid, "rows": len(rows)})
                rows_added += len(rows)
        size = csv_path.stat().st_size  # read after the writer is closed, so it includes the new rows
        items = record["items"] + added
        record = {
            "columns": COLUMNS,
            "bytes": size,
            "rows": record["rows"] + rows_added,
            "items": items,
            "last_run": {
                "scenes_added": len(added),
                "rows_added": rows_added,
                "skipped": skipped,
                "checksums_checked": bool(check_checksums),
            },
        }
        merge_store.save(record_path, record)
    return {
        "ok": True,
        "scenes_added": len(added),
        "rows_added": rows_added,
        "scenes_merged_total": len(items),
        "rows_merged_total": record["rows"],
        "skipped": skipped,
        "checksums_checked": bool(check_checksums),
    }
