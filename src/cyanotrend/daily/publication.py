"""Country/state folders and recoverable publication of daily files and the daily master.

All numerical rows and cells arrive already calculated. This module only groups
them for storage and replaces a date in the master under the daily writer lock.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import uuid
import zipfile

from ..common import atomic_json, digest, sync_dir

# One zip per state and date: <date>_<State>_<Country>_daily.zip holds the lakes CSV, the manifest and
# (when there are cells) the science file. The grid and the merge log stay loose beside it.
BUNDLE_SUFFIX = "daily.zip"
MERGE_LOG_SUFFIX = "merge.log"


def write_bundle(path, members):
    """Zip the member files by name, reopen the zip and check it before it is published."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for member in members:
            z.write(member, member.name)
    with zipfile.ZipFile(path) as z:
        if z.testzip() is not None:
            raise RuntimeError(f"Daily bundle failed its CRC check: {path.name}")
        if sorted(z.namelist()) != sorted(m.name for m in members):
            raise RuntimeError(f"Daily bundle members differ from the files written: {path.name}")


def _bundle_member_name(bundle, suffix):
    with zipfile.ZipFile(bundle) as z:
        names = [n for n in z.namelist() if n.endswith(suffix)]
    if len(names) != 1:
        raise ValueError(f"{Path(bundle).name} must hold exactly one file ending in {suffix}")
    return names[0]


def read_bundle_text(bundle, suffix):
    with zipfile.ZipFile(bundle) as z:
        return z.read(_bundle_member_name(bundle, suffix)).decode("utf-8")


def extract_bundle_member(bundle, suffix, directory):
    """Copy one member to `directory` (netCDF needs a real file) and return its path."""
    name = _bundle_member_name(bundle, suffix)
    with zipfile.ZipFile(bundle) as z:
        return Path(z.extract(name, directory))


def merge_log_text(day, country, state_name, manifest, run, written, finished):
    """Plain-text merge log for one state and date. Rewritten on every run of that date."""
    seconds = (finished - run["started"]).total_seconds()
    lines = [
        "CyanoTrend daily merge log",
        f"date: {day.isoformat()}   country: {country}   state: {state_name}",
        f"method: {run['method']}",
        f"run started (UTC): {run['started'].isoformat(timespec='seconds')}",
        f"log written (UTC): {finished.isoformat(timespec='seconds')}",
        f"duration: {seconds:.1f} s (merging and writing files)",
        f"processed scenes near this date (UTC day -1 to +1): {run['processed_scenes']}",
        "",
        "Counts for this state",
    ]
    lines += [f"  {key}: {value}" for key, value in manifest["counts"].items()]
    lines += ["", "Lakes not complete"]
    notes = []
    for status, key, label in (("waiting", "waiting_lakes", "missing scenes"),
                               ("unavailable", "unavailable_lakes", "failed scenes"),
                               ("partial", "partial_lakes", "failed or unavailable scenes")):
        for lake in manifest[key]:
            scenes = lake.get("missing_scenes") or lake.get("failed_scenes") or lake.get("failed_or_unavailable_scenes") or []
            notes.append(f"  Hylak_id {lake['Hylak_id']} {lake.get('Lake_name', '')}: {status}; "
                         f"{label}: {', '.join(scenes) if scenes else 'none listed'}")
    lines += notes or ["  none"]
    lines += ["", "Warnings (whole date)"]
    lines += [f"  {w}" for w in manifest.get("warnings", [])] or ["  none"]
    nasa = manifest.get("nasa_cyan_comparison", {}).get("lake_results", [])
    lines += ["", f"NASA CyAN comparison: {len(nasa)} lake(s) of this state with a NASA value"]
    lines += ["", "Files written"] + [f"  {name}" for name in written]
    return "\n".join(lines) + "\n"


class DailyPublisher:
    """Caller holds .daily.lock. A journal can finish interrupted file replacements."""

    def __init__(self, workspace, columns):
        self.root = workspace.output / "daily"
        self.columns = list(columns)
        self.master = self.root / "master_merged_daily.csv"
        self.backup = self.root / "master_merged_daily_backup.csv"
        self.journal = self.root / ".publication.json"

    def initialize(self):
        self.root.mkdir(parents=True, exist_ok=True)
        self.recover()
        if not self.master.exists():
            if self.backup.exists():
                raise ValueError("Daily master is missing while its backup exists")
            with self.master.open("x", newline="") as f:
                csv.writer(f).writerow(self.columns)
                f.flush()
                os.fsync(f.fileno())
            os.link(self.master, self.backup)
            sync_dir(self.root)
        with self.master.open(newline="") as f:
            if next(csv.reader(f), None) != self.columns:
                raise ValueError("Daily master schema mismatch")

    def stage(self):
        folder = self.root / ".pending" / uuid.uuid4().hex
        folder.mkdir(parents=True)
        return folder

    def _path(self, relative):
        path = self.root / relative
        if Path(relative).is_absolute() or not path.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("Daily publication path escapes the daily folder")
        return path

    def recover(self):
        if not self.journal.exists():
            return
        record = json.loads(self.journal.read_text())
        # Validate every recoverable file before changing any of them.
        for item in record["files"]:
            target, source = self._path(item["target"]), self._path(item["source"])
            if target.is_file() and digest(target) == item["sha256"]:
                continue
            if not source.is_file() or digest(source) != item["sha256"]:
                raise RuntimeError(f"Daily publication recovery needs intact staged file: {item['target']}")
        for item in record["files"]:
            target, source = self._path(item["target"]), self._path(item["source"])
            if target.is_file() and digest(target) == item["sha256"]:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)
            sync_dir(target.parent)
        for relative in record["remove"]:
            target = self._path(relative)
            target.unlink(missing_ok=True)
            if target.parent.exists():
                sync_dir(target.parent)
        # Remove the journal last. Replaying it preserves the same prior master.
        self.journal.unlink()
        sync_dir(self.root)
        shutil.rmtree(self._path(record["staging"]))

    def publish(self, day, rows, products, staging, replace_ids=None):
        """Commit all state products for one date plus its deduplicated master rows.

        replace_ids: None replaces the whole date in the master and removes the date's files of states
        that no longer have a record. A set of Hylak_ids (a run limited to one state) replaces only
        those lakes' rows and leaves every other lake's rows and every other folder untouched.
        """
        self.initialize()
        stamp = day.isoformat()
        keys = set()
        for row in rows:
            key = (str(row["date_solar"]), int(row["Hylak_id"]))
            if key[0] != stamp or key in keys:
                raise ValueError("Daily publication contains a wrong date or duplicate lake/date row")
            keys.add(key)
        if replace_ids is not None:
            replace_ids = {int(i) for i in replace_ids}
            if any(key[1] not in replace_ids for key in keys):
                raise ValueError("Restricted daily publication contains a lake outside its scope")
        new_master = staging / "master.next.csv"
        with self.master.open(newline="") as src, new_master.open("w", newline="") as dst:
            reader = csv.DictReader(src)
            if reader.fieldnames != self.columns:
                raise ValueError("Daily master schema mismatch")
            writer = csv.DictWriter(dst, fieldnames=self.columns)
            writer.writeheader()
            previous_keys = set()
            for row in reader:
                key = (row["date_solar"], int(row["Hylak_id"]))
                date.fromisoformat(key[0])
                if key in previous_keys:
                    raise ValueError("Duplicate lake/date key in existing daily master")
                previous_keys.add(key)
                if key[0] != stamp or (replace_ids is not None and key[1] not in replace_ids):
                    writer.writerow(row)
            writer.writerows(rows)
            dst.flush()
            os.fsync(dst.fileno())
        # Snapshot the previous master before any replacement. This also works
        # when a rerun produces identical bytes and when recovery runs twice.
        previous = staging / "master.previous.csv"
        os.link(self.master, previous)
        targets = {str(Path(target)) for target in products}
        remove = []
        # Every state folder of this date has a grid file, so the grid names find all of them.
        pattern = f"*/*/{day.year:04d}/{day.month:02d}/{day.day:02d}/{stamp}_*_grid.nc"
        for old in (self.root.glob(pattern) if replace_ids is None else ()):
            prefix = old.name[: -len("grid.nc")]  # e.g. 2025-07-02_California_USA_
            for suffix in (BUNDLE_SUFFIX, MERGE_LOG_SUFFIX, "grid.nc", "lakes.csv", "science.nc", "manifest.json"):
                relative = str(old.with_name(prefix + suffix).relative_to(self.root))
                if relative not in targets:
                    remove.append(relative)
        all_products = list(products.items()) + [
            (self.backup.name, previous), (self.master.name, new_master),
        ]
        files = []
        for relative, source in all_products:
            self._path(relative)
            with Path(source).open("rb") as f:
                os.fsync(f.fileno())
            files.append({"target": str(relative), "source": str(Path(source).relative_to(self.root)),
                          "sha256": digest(source)})
        sync_dir(staging)
        atomic_json(self.journal, {"date_solar": stamp, "files": files, "remove": remove,
                                   "staging": str(staging.relative_to(self.root))})
        self.recover()


def publish_day(workspace, day, rows, cells, manifest, lake_scene_ids, region_of, replace_ids=None, run=None):
    """Partition finished results by the country/state that owns each lake's record.

    region_of: Hylak_id -> {country, state_id, state_name, basis} (see regions.py). Each lake has
    exactly one region, so a lake shared between states or countries is written once.
    replace_ids: Hylak_ids a run limited to one state is allowed to replace (None: the whole date).
    run: {started (aware datetime), method, processed_scenes} for the merge log; defaults to now.
    """
    from ..common import daily_file_prefix
    from .merge import CSV_COLUMNS, _write_csv, _write_daily_grid, day_folder, detection_limit
    from .science import write_daily_science

    groups = {}
    for hylak_id, region in region_of.items():
        relative = day_folder(workspace, day, region["country"], region["state_name"]).relative_to(workspace.output / "daily")
        group = groups.setdefault(relative, {"country": region["country"], "state_id": region["state_id"],
                                             "state_name": region["state_name"], "ids": set(), "basis": {}})
        group["ids"].add(int(hylak_id))
        group["basis"][str(int(hylak_id))] = region["basis"]
    run = run or {"started": datetime.now(timezone.utc), "method": manifest.get("within_pass_method"),
                  "processed_scenes": 0}
    merge_logs = workspace.output / "logs" / "merge_logs"
    pending_logs = []
    publisher = DailyPublisher(workspace, CSV_COLUMNS)
    publisher.initialize()
    staging = publisher.stage()
    products, folders = {}, []
    try:
        for relative, group in sorted(groups.items()):
            ids = group["ids"]
            state_rows = [r for r in rows if int(r["Hylak_id"]) in ids]
            state_cells = [c for c in cells if c[0] in ids]
            state_scenes = set().union(*(lake_scene_ids.get(i, set()) for i in ids))
            selected = lambda values: [v for v in values if int(v["Hylak_id"]) in ids]
            waiting = selected(manifest["waiting_lakes"])
            partial = selected(manifest["partial_lakes"])
            unavailable = selected(manifest["unavailable_lakes"])
            state_manifest = {
                **manifest,
                "output_region": {
                    "country": group["country"], "state_id": group["state_id"], "state_name": group["state_name"],
                    "assignment": "one record per lake, under the region that processed it first "
                                  "(first_plan_region; else HydroLAKES pour_point; else first_scene_region)",
                    "lake_basis": group["basis"],
                },
                "date_counts": manifest["counts"],
                "counts": {
                    "lakes_touched_by_processed_scenes": len(ids),
                    "merged_complete": len(state_rows),
                    "merged_partial": len(partial), "waiting": len(waiting), "unavailable": len(unavailable),
                },
                "waiting_lakes": waiting, "partial_lakes": partial, "unavailable_lakes": unavailable,
                "acquisitions": [a for a in manifest["acquisitions"]
                                 if any(v["id"] in state_scenes for v in a["versions"])],
                "scene_grid_files": {k: v for k, v in manifest["scene_grid_files"].items() if k in state_scenes},
                "warnings_scope": "date-wide",
                "nasa_cyan_comparison": {
                    **manifest.get("nasa_cyan_comparison", {}),
                    "lake_results": selected(manifest.get("nasa_cyan_comparison", {}).get("lake_results", [])),
                    "coverage_status_counts_scope": "date-wide",
                },
            }
            folder = staging / relative
            folder.mkdir(parents=True)
            work = staging / "work" / relative  # zip members live here, outside the published folder
            work.mkdir(parents=True)
            prefix = daily_file_prefix(day, group["country"], group["state_name"])
            lakes_file = work / f"{prefix}_lakes.csv"
            _write_csv(lakes_file, state_rows)
            manifest_file = work / f"{prefix}_manifest.json"
            atomic_json(manifest_file, state_manifest)
            members = [lakes_file, manifest_file]
            if state_cells and all(len(c) > 7 for c in state_cells):
                science_file = work / f"{prefix}_science.nc"
                write_daily_science(science_file, day, manifest["within_pass_method"],
                                    state_cells, state_rows, detection_limit())
                members.append(science_file)
            write_bundle(folder / f"{prefix}_{BUNDLE_SUFFIX}", members)
            _write_daily_grid(folder / f"{prefix}_grid.nc", day, manifest["within_pass_method"], state_cells)
            log_path = merge_logs / f"{prefix}_{MERGE_LOG_SUFFIX}"
            written = [f"{prefix}_{BUNDLE_SUFFIX}", f"{prefix}_grid.nc", log_path.name]
            # The log is written after the publish commits, so it only describes data that exists.
            pending_logs.append((log_path, (day, group["country"], group["state_name"], state_manifest, run, written)))
            for path in folder.iterdir():
                products[str(relative / path.name)] = path
            folders.append(str(publisher.root / relative))
        publisher.publish(day, rows, products, staging, replace_ids)
        finished = datetime.now(timezone.utc)
        for log_path, args in pending_logs:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(merge_log_text(*args, finished=finished), encoding="utf-8")
    finally:
        # Once a journal exists, its staged files are required for recovery.
        if not publisher.journal.exists() and staging.exists():
            shutil.rmtree(staging)
    return folders


def write_failed_merge_log(workspace, day, started, country, state_id, trace):
    """A merge that raised has no state folder; its log goes to logs/merge_logs/merge_log_failed."""
    folder = workspace.output / "logs" / "merge_logs" / "merge_log_failed"
    folder.mkdir(parents=True, exist_ok=True)
    finished = datetime.now(timezone.utc)
    path = folder / f"{day.isoformat()}_{finished.strftime('%Y%m%dT%H%M%SZ')}_failed_merge.log"
    text = "\n".join([
        "CyanoTrend daily merge FAILED",
        f"date: {day.isoformat()}   scope: {country or 'all countries'} {state_id or ''}".rstrip(),
        f"run started (UTC): {started.isoformat(timespec='seconds')}",
        f"failed at (UTC): {finished.isoformat(timespec='seconds')}",
        "",
        trace.rstrip(),
    ]) + "\n"
    path.write_text(text, encoding="utf-8")
    return path
