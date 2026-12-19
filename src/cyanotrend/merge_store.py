"""Append-only CSV with a record file. Shared by merge_scenes.py and merge_daily.py.

The CSV only grows at its end. The record stores the byte length of the CSV after the last
completed run. Before each run:
  - bytes after the recorded length are cut off (left by an interrupted run);
  - a CSV shorter than its record, or a record without its CSV, is refused and nothing is changed;
  - a CSV without a record is accepted only when it holds exactly the header line.
Old rows are never read or copied.
"""

from __future__ import annotations

import csv
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path

from .common import atomic_json, sync_dir


def _header_bytes(columns):
    buffer = io.StringIO()
    csv.writer(buffer).writerow(columns)
    return buffer.getvalue().encode("utf-8")


def load_record(record_path):
    record_path = Path(record_path)
    if not record_path.exists():
        return None
    return json.loads(record_path.read_text())


def prepare(csv_path, record_path, columns):
    """Make the CSV match its record, or create it. Returns the record to continue from.

    The caller must hold the run's lock. A fresh record has no items yet.
    """
    csv_path, record_path = Path(csv_path), Path(record_path)
    columns = list(columns)
    record = load_record(record_path)
    if record is None:
        header = _header_bytes(columns)
        if csv_path.exists():
            if csv_path.read_bytes() != header:
                raise RuntimeError(f"{csv_path.name} exists without {record_path.name}; refusing to change it")
        else:
            with csv_path.open("wb") as f:
                f.write(header)
                f.flush()
                os.fsync(f.fileno())
            sync_dir(csv_path.parent)
        return {"columns": columns, "bytes": len(header), "rows": 0, "items": [], "last_run": None}
    if record.get("columns") != columns:
        raise RuntimeError(f"{record_path.name} was written with other columns; refusing to change it")
    if not csv_path.exists():
        raise RuntimeError(f"{record_path.name} exists but {csv_path.name} is missing; refusing to change it")
    size = csv_path.stat().st_size
    recorded = int(record["bytes"])
    if size < recorded:
        raise RuntimeError(f"{csv_path.name} is shorter than its record; refusing to change it")
    if size > recorded:
        # Left behind by an interrupted run: it was never recorded, so it is removed.
        with csv_path.open("r+b") as f:
            f.truncate(recorded)
            f.flush()
            os.fsync(f.fileno())
    return record


@contextmanager
def appender(csv_path):
    """Yields a csv writer positioned at the end of the file; flushes and fsyncs on exit."""
    with Path(csv_path).open("a", newline="", encoding="utf-8") as f:
        yield csv.writer(f)
        f.flush()
        os.fsync(f.fileno())


def save(record_path, record):
    atomic_json(record_path, record)
