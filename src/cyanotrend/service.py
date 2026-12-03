"""Five independent scene subprocesses and exactly one CSV publisher."""

from __future__ import annotations
import concurrent.futures as cf
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import traceback
from .common import file_lock, utcnow
from .ledger import Ledger
from .publication import Publisher
from .worker import candidate_path
from .planning import import_plans


def cleanup(workspace, sid):
    """Remove only a validated scene-owned scratch directory."""
    import uuid

    uuid.UUID(sid)
    target = workspace.scratch / sid
    if target.is_symlink():
        raise RuntimeError("Refusing scene scratch symlink")
    if target.exists():
        shutil.rmtree(target)
    # Tiny operational lock files stay outside the science archive.


def failure_detail(workspace, sid):
    p = workspace.scratch / sid / "failure.json"
    if p.exists():
        return json.loads(p.read_text()).get("error", "Worker failed")
    return "Worker exited before producing a verified scene ZIP"


def reconcile(workspace, ledger, publisher, active_ids=()):
    """Finish ready ZIPs or retry abandoned attempts after their OS lock releases."""
    for record in ledger.rows():
        sid = record["id"]
        if sid in active_ids:
            continue
        if record["stage"] in {"complete_no_native", "skipped_no_lakes"}:
            cleanup(workspace, sid)
            continue
        if record["status"] not in ("running", "publishing"):
            continue
        try:
            with file_lock(
                workspace.output / ".scene-locks" / f"{sid}.lock", blocking=False
            ):
                scene = json.loads(record["scene_json"])
                candidate = candidate_path(workspace, sid)
                final = workspace.archive(scene)
                ready = (
                    candidate
                    if candidate.exists()
                    else final if final.exists() else None
                )
                if ready:
                    # Publication errors stop the coordinator, not an expensive
                    # scientific re-run. Pending/final ZIP remains recoverable.
                    started = time.monotonic()
                    stamp = utcnow()
                    publisher.publish(scene, record["reference_id"], ready)
                    ledger.timing(
                        sid,
                        record["attempts"],
                        "publication",
                        stamp,
                        time.monotonic() - started,
                        True,
                    )
                    cleanup(workspace, sid)
                else:
                    ledger.fail(sid, failure_detail(workspace, sid))
                    # Notebook KEEP_FAILED_SCRATCH=True: retain failure evidence for retries/inspection.
        except RuntimeError as e:
            if str(e).startswith("Another process holds"):
                continue
            raise


def _download(workspace, sid, scene):
    """The same staging call a worker makes for its own scene.

    The worker passes its scene folders through execution.configure(); here they
    are passed explicitly, since prefetch threads share the process settings.
    """
    from .core import staging
    from .execution import SCENE_FOLDERS

    scratch = workspace.scratch / sid
    folders = {key: scratch / folder for key, folder in SCENE_FOLDERS}
    return staging.stage_scene_efficient(
        scene,
        os.environ["CDSE_USERNAME"],
        os.environ["CDSE_PASSWORD"],
        raw_dir=folders["RAW_L1_DIR"],
        staging_dir=folders["STAGING_DIR"],
        export_dir=folders["EXPORT_DIR"],
    )


class Prefetcher:
    """Downloads the next queued scenes while every worker slot is busy.

    The coordinator waits for a scene's prefetch to finish before starting that
    scene's worker, so two writers never touch the same scene's files. A failed
    prefetch is only reported; the worker then downloads the scene itself.
    """

    def __init__(self, depth, download, threads=2):
        self.depth = depth
        self.download = download
        self.pool = cf.ThreadPoolExecutor(max_workers=threads, thread_name_prefix="prefetch")
        self.futures = {}

    def top_up(self, ledger):
        queued = ledger.queued(self.depth)
        wanted = {row["id"] for row in queued}
        for sid in list(self.futures):
            if sid not in wanted and self.futures[sid].done():
                del self.futures[sid]
        for row in queued:
            if row["id"] not in self.futures:
                scene = json.loads(row["scene_json"])
                self.futures[row["id"]] = self.pool.submit(self.download, row["id"], scene)

    def wait(self, sid):
        future = self.futures.pop(sid, None)
        if future is None:
            return
        try:
            future.result()
        except Exception as exc:
            print(
                f"{utcnow()} prefetch for {sid} failed ({type(exc).__name__}); "
                "the worker will download it\n"
                + "".join(traceback.format_exception(exc)),
                flush=True,
            )

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)


def pin_command(command, core):
    """Start a worker on one core. taskset execs the worker, so its pid is unchanged.

    Children (l2gen, getanc) inherit the affinity, so a scene's whole serial run
    stays on its own core and does not migrate or share it with another worker.
    """
    return ["taskset", "-c", str(core), *command]


def serve(
    workspace,
    workers=5,
    once=False,
    poll_seconds=5,
    auto_daily=False,
    prefetch=False,
    cores=None,
):
    if workers < 1:
        raise ValueError("workers must be positive")
    free_cores = None
    if cores is not None:
        cores = sorted(set(int(c) for c in cores))
        if workers > len(cores):
            raise ValueError(
                f"workers ({workers}) must not exceed reserved cores ({len(cores)}); "
                "each worker is pinned to one core"
            )
        if shutil.which("taskset") is None:
            raise RuntimeError("core pinning needs the taskset command (util-linux)")
        free_cores = list(cores)
    workspace.ensure()
    from .preflight import check

    report = check(workspace)
    if not report["ok"]:
        raise RuntimeError("Preflight failed: " + "; ".join(report["errors"]))
    if not os.environ.get("CDSE_USERNAME") or not os.environ.get("CDSE_PASSWORD"):
        raise ValueError(
            "CDSE_USERNAME and CDSE_PASSWORD are required (or use the CLI secure prompt)"
        )
    ledger = Ledger(workspace.db)
    active = {}
    stopping = False
    auto = None
    prefetcher = (
        Prefetcher(workers, lambda sid, scene: _download(workspace, sid, scene))
        if prefetch
        else None
    )
    if auto_daily:
        from .daily.auto import AutoDaily

        auto = AutoDaily(workspace, ledger)

    def stop(signum, frame):
        nonlocal stopping
        stopping = True
        print("Stopping new claims; allowing active scenes to finish.", flush=True)

    previous = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        with file_lock(workspace.output / ".service.lock", blocking=False):
            publisher = Publisher(workspace, ledger)
            publisher.initialize()
            reconcile(workspace, ledger, publisher)
            if auto:
                auto.start()
            while True:
                import_plans(workspace, ledger)
                for sid, (proc, log, core) in list(active.items()):
                    if proc.poll() is not None:
                        log.close()
                        del active[sid]
                        if core is not None:
                            free_cores.append(core)
                reconcile(workspace, ledger, publisher, active)
                if prefetcher and not stopping:
                    prefetcher.top_up(ledger)
                while not stopping and len(active) < workers:
                    job = ledger.claim()
                    if not job:
                        break
                    sid = job["id"]
                    if prefetcher:
                        prefetcher.wait(sid)
                    path = (
                        workspace.output
                        / "logs"
                        / f"{sid}_attempt{job['attempts']}.log"
                    )
                    log = path.open("w")
                    command = [
                        sys.executable,
                        "-m",
                        "cyanotrend.worker",
                        "--output",
                        str(workspace.output),
                        "--references",
                        str(workspace.references),
                        "--scratch",
                        str(workspace.scratch),
                        "--ocssw",
                        str(workspace.ocssw),
                        "--scene-id",
                        sid,
                        "--attempt",
                        str(job["attempts"]),
                    ]
                    core = None
                    if free_cores is not None:
                        core = free_cores.pop(0)
                        command = pin_command(command, core)
                    try:
                        proc = subprocess.Popen(
                            command, stdout=log, stderr=subprocess.STDOUT
                        )
                    except BaseException:
                        log.close()
                        if core is not None:
                            free_cores.append(core)
                        ledger.fail(sid, "Unable to start worker")
                        raise
                    active[sid] = (proc, log, core)
                    pinned = "" if core is None else f" on core {core}"
                    print(
                        f"{utcnow()} started {sid} attempt {job['attempts']}{pinned} "
                        f"(batch {job['attempts'] - job['retry_start_attempt']}/3; {len(active)}/{workers} workers)",
                        flush=True,
                    )
                if auto:
                    # One merge at a time. After Ctrl-C no new merge starts; a running one is finished.
                    auto.tick(allow_new=not stopping)
                if not active:
                    merging = bool(auto) and auto.running()
                    if stopping:
                        if not merging:
                            break
                    else:
                        pending = [
                            r
                            for r in ledger.rows()
                            if r["status"] in ("queued", "retry", "running", "publishing")
                        ]
                        if once and not pending and not merging and not (auto and auto.has_work()):
                            break
                time.sleep(min(poll_seconds, 5))
    finally:
        # Unexpected coordinator errors must not leave unmanaged running jobs.
        if auto:
            auto.shutdown()
        if prefetcher:
            prefetcher.close()
        for proc, log, _core in active.values():
            if proc.poll() is None:
                proc.terminate()
        for proc, log, _core in active.values():
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            log.close()
        for s, handler in previous.items():
            signal.signal(s, handler)
    return ledger.summary()
