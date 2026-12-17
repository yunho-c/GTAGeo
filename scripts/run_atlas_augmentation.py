"""Resumable, ground-only O16W collection. Run with GTAGeo-O16W's Python."""
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
import shutil
import sys
import time
import traceback

import augmentation_storage as storage
import atlas_media
from atlas_augmentation_plan import CATALOG, CONDITIONS, ROOT, RUNTIME, SPOOL, pairs, seed_pilot, write_stations
from run_atlas_pilot import REPO, build_runtime, digest, load, prepare, save, start
from verify_pilot_panoramas import monitor

sys.path.insert(0, str(REPO / "data/atlas-ops"))
import atlas

STATUS = ROOT / "status.json"
STOP = ROOT / "stop-after-batch"
RECEIPTS = ROOT / "receipts"
GIB = 2**30
ROUTES = (storage.LOCAL, storage.EXT4, storage.TOSHIBA)
JXL_EXPORT = "jxl-d05-mm-v1"


def event(message):
    with (ROOT / "events.log").open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')} {message}\n")


def receipt_path(key):
    return RECEIPTS / key / "receipt.json"


def use_jxl_export(receipts):
    """Resolve explicitly retired pairs in memory. The capture receipts stay immutable."""
    marker = ROOT / "jxl-export.json"
    if not marker.exists():
        return {}
    export = storage.root(storage.LOCAL).parent / JXL_EXPORT
    if digest(export / "complete.json") != load(marker)["complete_sha256"]:
        raise ValueError("JXL completion record differs from the selected export")
    manifest = load(export / "complete.json")

    def catalog(name):
        path = export / "catalog" / name
        if digest(path) != manifest["catalog_sha256"][name]:
            raise ValueError(f"JXL catalog checksum mismatch for {name}")
        return load(path)

    sources = catalog("augmentation-source-receipts.json")
    outputs = catalog("augmentation.json")
    if outputs.keys() != sources.keys() or len(outputs) != manifest["augmentation_verified"]:
        raise ValueError("JXL coverage differs from the original archive")
    updated = {}
    for key, source in sources.items():
        out = outputs[key]
        if (receipts.get(key) != source or out["relative"] != f"{storage.RUN}/{key}"
                or out["source_volume"] != source["volume"]
                or any(out[field] != source[field] for field in ("station_id", "condition", "split"))
                or set(out["sha256"]) != {"capture.json", *atlas_media.JXL}):
            raise ValueError(f"Unmatched JXL source receipt for {key}")
        updated[key] = dict(source, volume=storage.LOCAL, archive_root=f"{JXL_EXPORT}/{storage.RUN}",
                            source_volume=source["volume"], bytes=out["bytes"], sha256=out["sha256"])
    receipts.update(updated)
    return {key: source["sha256"]["capture.json"] for key, source in sources.items()}


def active_row(session):
    try:
        return (session / "active-row.txt").read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def check_record(pair, directory):
    meta = load(directory / "capture.json")
    if (meta["station_id"] != pair["station_id"] or meta["condition"] != pair["condition"]
            or meta["archived_center_offset_m"] > .02 or len(meta["views"]) != 18
            or {p.name for p in directory.iterdir()} != {"capture.json", *atlas_media.media_names(meta)}):
        raise ValueError(f"Invalid capture identity or geometry for {pair['key']}")
    for view in meta["views"]:
        observed = view["observed"]
        weather = observed["weather"].upper()
        if weather == "RAINING":
            weather = "RAIN"
        if weather != pair["weather"] or observed["time"] != pair["clock"] + ":00":
            raise ValueError(f"Wrong environment at {pair['key']}")
    if any(digest(directory / file) != value for file, value in meta["sha256"].items()):
        raise ValueError(f"Checksum mismatch in staging for {pair['key']}")
    return meta


class Archive:
    """One independent writer. A capture stays on C: until a verified receipt exists."""

    def __init__(self, plan):
        self.plan = plan
        self.receipts = {}
        self.staged = set()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.tasks = deque()
        self.preferred = storage.LOCAL
        self.migrated = set()
        self.backups = deque()
        self.seeds = load(ROOT / "pilot-seeds.json")
        for file in RECEIPTS.glob("*/*/receipt.json"):
            rec = load(file)
            key = rec["relative"]
            if file != receipt_path(key) or rec["station_id"] != plan[key]["station_id"]:
                raise ValueError(f"Unexpected archive receipt {file}")
            self.receipts[key] = rec
        self.exported = use_jxl_export(self.receipts)
        if self.receipts:
            self.preferred = max(self.receipts.values(), key=lambda r:r["archived"])["volume"]
        for file in sorted(SPOOL.glob("*/*/capture.json"), key=lambda p:p.stat().st_mtime):
            key = file.parent.relative_to(SPOOL).as_posix()
            if key in self.exported:
                # The old queue record is provenance only. It cannot be replayed on failover.
                if digest(file) != self.exported[key] or set(file.parent.iterdir()) != {file}:
                    raise ValueError(f"Unexpected queue contents for retired capture {key}")
                continue
            if key in self.receipts:
                self.backups.append(key)
            else:
                self.enqueue(plan[key])

    def enqueue(self, pair):
        key = pair["key"]
        if key not in self.staged and key not in self.receipts:
            self.staged.add(key)
            self.tasks.append((key, self.pool.submit(self.upload, pair)))

    def upload(self, pair):
        key = pair["key"]
        folder = SPOOL / key
        meta = check_record(pair, folder)
        files = {name: folder / name for name in ("capture.json", *atlas_media.media_names(meta))}
        order = [self.preferred] + [v for v in ROUTES if v != self.preferred]
        for volume in order:
            try:
                before = time.monotonic()
                receipt = storage.send(volume, key, files)
                if any(receipt["sha256"][k] != v for k,v in meta["sha256"].items()):
                    raise ValueError("Archive hashes differ from the capture")
                receipt.update(station_id=pair["station_id"], split=pair["split"], condition=pair["condition"],
                               captured=meta["completed"], archived=time.time(), session=meta["session"],
                               reused_pilot=self.seeds.get(key) == receipt["sha256"]["capture.json"],
                               archive_seconds=round(time.monotonic()-before, 3),
                               pose_delta_m=meta["archived_center_offset_m"])
                if volume != self.preferred:
                    receipt["failover_from"] = self.preferred
                path = receipt_path(key)
                path.parent.mkdir(parents=True, exist_ok=True)
                save(path, receipt)
                if volume != self.preferred:
                    event(f"Archive switched from {self.preferred} to {volume} at {key}")
                self.preferred = volume
                return receipt
            except Exception as error:
                event(f"{volume} could not publish {key}: {error}")
        raise OSError("All archive destinations failed for " + key)

    def poll(self):
        while self.tasks and self.tasks[0][1].done():
            key, future = self.tasks.popleft()
            try:
                rec = future.result()
            except Exception as error:
                event(f"Keeping {key} on C: for retry: {error}")
                # Limit the retry rate when all three volumes are offline.
                if not self.tasks:
                    self.pool.submit(time.sleep, 30)
                self.staged.remove(key)
                self.enqueue(self.plan[key])
                return
            self.staged.remove(key)
            self.receipts[key] = rec
            self.backups.append(key)
            event(f"Archived {key} on {rec['volume']} in {rec['archive_seconds']} s")
            old = rec.get("failover_from")
            if old and old not in self.migrated:
                self.migrated.add(old)
                recoverable = [k for k in self.backups if self.receipts[k]["volume"] == old]
                event(f"Re-publishing {len(recoverable)} retained pairs from {old} after failover")
                for k in recoverable:
                    self.backups.remove(k)
                    # Keep the original on-disk receipt until the replacement is verified.
                    del self.receipts[k]
                    self.enqueue(self.plan[k])
            # Keep two full batches for immediate recovery after a removable-disk failure.
            while len(self.backups) > 288:
                self.release(self.backups.popleft())

    def release(self, key):
        folder = SPOOL / key
        if not folder.exists():
            return
        if folder.resolve().parent.parent != SPOOL.resolve() or key not in self.receipts:
            raise ValueError(f"Unexpected queue path {folder}")
        meta = load(folder / "capture.json")
        names = (*atlas_media.media_names(meta), "capture.json")
        if {**meta["sha256"], "capture.json": digest(folder / "capture.json")} != self.receipts[key]["sha256"]:
            raise ValueError(f"Receipt and staged media differ for {key}")
        for name in names:
            (folder / name).unlink(missing_ok=True)
        folder.rmdir()

    def audit(self):
        if self.exported:
            base = storage.root(storage.LOCAL).parent / JXL_EXPORT / storage.RUN
            for i, key in enumerate(self.exported, 1):
                storage.verify(base / key, self.receipts[key]["sha256"])
                if i % 500 == 0 or i == len(self.exported):
                    event(f"Read back {i}/{len(self.exported)} in {JXL_EXPORT}")
        for volume in ROUTES:
            entries = {k:r["sha256"] for k,r in self.receipts.items()
                       if r["volume"] == volume and k not in self.exported}
            if not entries:
                continue
            for start_at in range(0, len(entries), 128):
                chunk = {k:entries[k] for k in list(entries)[start_at:start_at+128]}
                errors = storage.audit(volume, chunk)
                if errors:
                    raise OSError(f"{volume} failed final readback for {errors}")
                event(f"Read back {min(start_at+128,len(entries))}/{len(entries)} on {volume}")

    def finish(self):
        if self.receipts.keys() != self.plan.keys():
            raise ValueError("Archive coverage mismatch")
        self.audit()
        summary = dict(total=len(self.plan), conditions=CONDITIONS, source_index=load(CATALOG)["source_sha256"],
                       archive_counts=Counter(r["volume"] for r in self.receipts.values()),
                       bytes=sum(r["bytes"] for r in self.receipts.values()), verified_at=time.time())
        if (ROOT / "verification.json").exists():
            if load(ROOT / "index.json") != self.receipts:
                raise ValueError("Published index changed")
            summary = load(ROOT / "verification.json")
        else:
            save(ROOT / "index.json", self.receipts)
            save(ROOT / "verification.json", summary)
        for volume in summary["archive_counts"]:
            storage.send(volume, "catalog", {file.name:file for file in (CATALOG, ROOT/"index.json", ROOT/"verification.json")})
        while self.backups:
            self.release(self.backups.popleft())
        save(ROOT / "complete.json", summary)


class Collection:
    def __init__(self, plan):
        self.plan = plan
        self.archive = Archive(plan)
        self.session = None
        self.last_status = 0
        self.errors = Counter()
        self.started = load(ROOT/"started.json")["time"]
        self.pause_until = 0
        self.failures = 0

    def status(self, state, force=False):
        self.archive.poll()
        if not force and time.monotonic() - self.last_status < 10:
            return
        self.last_status = time.monotonic()
        receipts = self.archive.receipts.values()
        active = self.session
        current = active_row(active) if active else ""
        now = time.time()
        save(STATUS, dict(state=state, pid=os.getpid(), updated=datetime.now().astimezone().isoformat(),
                          started=self.started, requested=len(self.plan), archived=len(receipts),
                          verified_on_C_awaiting_archive=len(self.archive.staged),
                          remaining_to_capture=len(self.plan)-len(receipts)-len(self.archive.staged),
                          station_conditions=Counter(r["condition"] for r in receipts),
                          archived_by_split=Counter(r["split"] for r in receipts),
                          storage=Counter(r["volume"] for r in receipts),
                          archived_bytes=sum(r["bytes"] for r in receipts),
                          pilot_pairs=sum(r["reused_pilot"] for r in receipts),
                          new_last_hour=sum(not r["reused_pilot"] and r["captured"] >= now-3600 for r in receipts),
                          current_session=active.name if active else None, current_row=current,
                          local_free_gib=round(shutil.disk_usage(ROOT).free/GIB,1),
                          retries=dict(self.errors)))

    def progress(self, session):
        if (session/".battery-pause").exists():
            self.status("battery pause")
            return
        if shutil.disk_usage(ROOT).free < 9*GIB:
            raise OSError("Staging space low")
        if time.monotonic() - self.last_status >= 10:
            self.status("capturing" if (session/"active-row.txt").exists() else "starting Story Mode")
            script = atlas.GAME / "ScriptHookVDotNet.log"
            if (script.exists() and script.stat().st_mtime >= session.stat().st_ctime and
                    "Aborted script DataGeneration.GameInterface" in atlas.tail(script)):
                shutil.copy2(script, session / "logs/script-abort.log")
                raise RuntimeError("Game script aborted")

    def capture(self, batch):
        session = prepare(batch, RUNTIME)
        self.session = atlas.ROOT = session
        event(f"Starting {session.name}, {len(batch)} pairs from {batch[0]['key']}")
        self.status("starting Story Mode", True)
        try:
            worker = start(session, atlas)
            try:
                monitor(session, SPOOL, RUNTIME, worker, self.archive.enqueue, self.progress)
            finally:
                game = atlas.owned_game(session)
                if game:
                    game.Terminate()
                worker.wait(timeout=480)
                scratch = (session / "ground-view-pano").resolve()
                if scratch.parent != session or session.parent != ROOT:
                    raise ValueError("Unexpected scratch path")
                for file in scratch.iterdir():
                    if file.is_file():
                        file.unlink()
        finally:
            if not atlas.api().Win32_Process(Name="GTA5.exe"):
                atlas.restore_deployment()
            self.session = None

    def run(self):
        while True:
            self.status("selecting batch", True)
            if STOP.exists():
                self.status("paused after batch", True)
                return
            if self.archive.staged and (len(self.archive.staged) >= 144 or
                                        len(self.archive.receipts) + len(self.archive.staged) == len(self.plan)):
                self.status("draining archive", True)
                time.sleep(10)
                continue
            if len(self.archive.receipts) == len(self.plan):
                self.status("verifying archive", True)
                try:
                    self.archive.finish()
                except OSError as error:
                    event(f"Final verification needs retry: {error}")
                    self.status("waiting for archive verification retry", True)
                    time.sleep(600)
                    continue
                self.status("complete", True)
                return
            if time.time() < self.pause_until or shutil.disk_usage(ROOT).free < 16*GIB:
                self.status("waiting for retry or staging space", True)
                time.sleep(30)
                continue
            if atlas.api().Win32_Process(Name="GTA5.exe"):
                self.status("waiting for existing GTA session", True)
                time.sleep(30)
                continue
            pending = [p for k,p in self.plan.items() if k not in self.archive.receipts and k not in self.archive.staged]
            pending.sort(key=lambda p:self.errors[p["key"]])
            limit = 96 if self.failures else 144
            batch = [p for p in pending if p["condition"] == pending[0]["condition"]][:limit]
            try:
                self.capture(batch)
                self.failures = 0
            except Exception:
                event(traceback.format_exc())
                i = active_row(atlas.ROOT)
                if i.isdigit() and int(i) < len(batch):
                    self.errors[batch[int(i)]["key"]] += 1
                self.failures += 1
                self.pause_until = time.time() + min(1800, 30 * 2**min(6,self.failures-1))
                self.status("recovering capture", True)


def main():
    lock = atlas.singleton("Augmentation20261211")
    if not lock:
        raise RuntimeError("This collection is already running")
    if (ROOT / "complete.json").exists():
        return
    if not CATALOG.exists():
        write_stations()
    if not (RUNTIME / "mod/bin/x64/Release/DataGeneration.dll").exists():
        build_runtime(RUNTIME)
    atlas.RUNTIME = RUNTIME
    plan = pairs()
    if not (ROOT / "pilot-seeds.json").exists():
        seed_pilot(plan)
    if not (ROOT / "started.json").exists():
        save(ROOT / "started.json", dict(time=time.time(), plan_sha256=digest(CATALOG),
                                        mod_sha256=digest(RUNTIME / "mod/bin/x64/Release/DataGeneration.dll")))
    pinned = load(ROOT / "started.json")
    if digest(CATALOG) != pinned["plan_sha256"] or digest(RUNTIME / "mod/bin/x64/Release/DataGeneration.dll") != pinned["mod_sha256"]:
        raise ValueError("Active collection inputs changed")
    SPOOL.mkdir(exist_ok=True)
    run = Collection(plan)
    try:
        run.run()
    except Exception:
        event(traceback.format_exc())
        run.status("interrupted", True)
        raise
    finally:
        run.archive.pool.shutdown(wait=True)


if __name__ == "__main__":
    main()
