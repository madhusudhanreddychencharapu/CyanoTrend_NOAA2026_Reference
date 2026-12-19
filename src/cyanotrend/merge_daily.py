"""Append new daily ZIPs to master_merged_daily_upd.csv. The file is never rewritten and no backup is made.

Each state and date has one <date>_<State>_<Country>_daily.zip holding its lakes CSV. This command
appends the lakes rows of every daily ZIP that is not yet listed in master_merged_daily_upd_record.json.

A ZIP that was already merged but has changed since (size or modification time) is reported and not
added again: the combined file would then need a full rebuild, which is not designed yet.
Files inside a .pending folder are work in progress and are ignored.
"""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path

from .common import file_lock
from .daily.merge import CSV_COLUMNS
from .daily.publication import read_bundle_text
from . import merge_store

CSV_NAME = "master_merged_daily_upd.csv"
RECORD_NAME = "master_merged_daily_upd_record.json"
LOCK_NAME = ".merge-daily.lock"
BUNDLE_SUFFIX = "_daily.zip"
LAKES_SUFFIX = "_lakes.csv"


def _signature(path):
    stat = os.stat(path)
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def daily_bundles(root):
    """Every daily ZIP under the daily folder, as paths relative to it, skipping .pending."""
    root = Path(root)
    found = []
    for path in root.rglob(f"*{BUNDLE_SUFFIX}"):
        relative = path.relative_to(root)
        if ".pending" in relative.parts or not path.is_file():
            continue
        found.append(relative.as_posix())
    return sorted(found)


def read_lakes_rows(bundle):
    text = read_bundle_text(bundle, LAKES_SUFFIX)
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header != CSV_COLUMNS:
        raise ValueError("Daily lakes CSV schema mismatch")
    rows = [row for row in reader if row]
    for row in rows:
        if len(row) != len(CSV_COLUMNS):
            raise ValueError("Daily lakes CSV row has the wrong number of columns")
    return rows


def merge(workspace):
    """Append every new daily ZIP. Returns a summary dict."""
    root = workspace.output / "daily"
    root.mkdir(parents=True, exist_ok=True)
    csv_path, record_path = root / CSV_NAME, root / RECORD_NAME
    with file_lock(root / LOCK_NAME, blocking=False):
        record = merge_store.prepare(csv_path, record_path, CSV_COLUMNS)
        merged = {item["file"]: item["signature"] for item in record["items"]}
        present = daily_bundles(root)
        new, changed, skipped = [], [], []
        rows_added = 0
        with merge_store.appender(csv_path) as writer:
            for relative in present:
                if relative in merged:
                    if _signature(root / relative) != merged[relative]:
                        changed.append(relative)
                    continue
                bundle = root / relative
                try:
                    rows = read_lakes_rows(bundle)
                except (ValueError, KeyError, OSError) as exc:
                    skipped.append({"file": relative, "reason": str(exc)})
                    continue
                writer.writerows(rows)
                new.append({"file": relative, "signature": _signature(bundle), "rows": len(rows)})
                rows_added += len(rows)
        missing = sorted(set(merged) - set(present))
        size = csv_path.stat().st_size  # read after the writer is closed, so it includes the new rows
        items = record["items"] + new
        record = {
            "columns": CSV_COLUMNS,
            "bytes": size,
            "rows": record["rows"] + rows_added,
            "items": items,
            "last_run": {
                "files_added": len(new),
                "rows_added": rows_added,
                "changed_not_added": changed,
                "missing_since_merge": missing,
                "skipped": skipped,
            },
        }
        merge_store.save(record_path, record)
    return {
        "ok": True,
        "files_added": len(new),
        "rows_added": rows_added,
        "files_merged_total": len(items),
        "rows_merged_total": record["rows"],
        "changed_not_added": changed,
        "missing_since_merge": missing,
        "skipped": skipped,
    }
