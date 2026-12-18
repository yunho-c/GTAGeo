"""Resumable O16W static atlas. Only the matching local E volume may receive pairs."""
from collections import Counter
from datetime import datetime
import math
import os
from pathlib import Path
import shutil
import sys
import time
import tomllib
import traceback

import atlas_media
import augmentation_storage as storage
from review_static_pilot import hud_repetition
from static_rgb import RGBIndex
from run_atlas_pilot import ATLAS, REPO, build_runtime, digest, load, prepare, save, start
from run_static_pilot import CONDITIONS
from verify_pilot_panoramas import monitor

RUN = "static-20261217"
ROOT = ATLAS.parent / RUN
RUNTIME = ROOT / "runtime"
READY = ROOT / "ready"
RECEIPTS = ROOT / "receipts"
STOP = ROOT / "stop-after-batch"
GIB = 2**30
BATCH = 144
FILES = ("capture.json", *atlas_media.JXL)


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def event(message):
    with (ROOT / "events.log").open("a", encoding="utf-8") as f:
        f.write(f"{now()} {message}\n")


def save_status(value):
    # A Windows reader can briefly deny rename access to the prior snapshot.
    # Retry only this progress file. Archive and receipt failures stay visible.
    for delay in (.025, .05, .1, .2, .4, .8):
        try:
            return save(ROOT / "status.json", value)
        except PermissionError:
            time.sleep(delay)
    save(ROOT / "status.json", value)


def destination():
    path = storage.root(storage.LOCAL)
    if path.name != RUN or path.parent.name != "20m":
        raise ValueError("Unexpected destination")
    return path


def send(key, files):
    base = destination()
    receipt = storage.send(storage.LOCAL, key, files)
    storage.verify(base / key, receipt["sha256"])
    if base != destination():
        raise OSError("Volume changed during readback")
    return receipt


def plan_for(stations):
    if (len(stations) != 4256 or len({s["station_id"] for s in stations}) != 4256 or
            Counter(s["split"] for s in stations) != {"train":4021, "test":235}):
        raise ValueError("Unexpected station identity or split")
    plan = {}
    for condition, clock, weather in CONDITIONS:
        for i,s in enumerate(stations, 1):
            if s["station"] != f"station-{i:05d}" or any(
                    len(s[k]) != 3 or not all(map(math.isfinite,s[k])) for k in ("xyz","baseline_center")):
                raise ValueError(f"Invalid station {i}")
            key = s["station"] + "/" + condition
            plan[key] = dict(station=s["station"], station_id=s["station_id"], split=s["split"],
                             xyz=s["xyz"], baseline_center=s["baseline_center"], key=key,
                             condition=condition, clock=clock, weather=weather, static_scene=True)
    if len(plan) != 17024:
        raise ValueError("Incomplete atlas plan")
    return plan


def next_batch(plan, archived, failures, retry, limit=BATCH):
    # Finish each pass in order, including its ordinary retries. Isolate a station
    # that repeatedly crashes the renderer so it cannot starve the other passes.
    pending = [p for k,p in plan.items() if k not in archived and failures[k] < 6]
    if not pending:
        return []
    eligible = [p for p in pending if failures[p["key"]] < 3] or pending
    condition = eligible[0]["condition"]
    group = [p for p in eligible if p["condition"] == condition]
    group.sort(key=lambda p: (failures[p["key"]], p["key"] in retry))
    return [dict(p, attempt=2 if p["key"] in retry else 1) for p in group[:limit]]


def capture_runtime():
    """Resolve the tested timing variant at a batch boundary, keeping original pins intact."""
    approval = ROOT / "timing-approved.json"
    if not approval.exists():
        return RUNTIME, None
    profile = load(approval)
    if (profile.get("name") != "static-timing-v1" or profile.get("approved") is not True
            or profile.get("started_sha256") != digest(ROOT / "started.json")):
        raise ValueError("Timing approval does not match this atlas")
    candidate = ROOT / "runtime-timing"
    files = {"mod/bin/x64/Release/DataGeneration.dll", "template.toml", "mod/DataGenerator.cs",
             "mod/CaptureConditions.cs", "mod/StaticSceneGuard.cs", "generate_data.py",
             "atlas_rgb.py", "scripts/atlas_media.py"}
    if (set(profile["sha256"]) != files
            or any(digest(candidate / k) != profile["sha256"][k] for k in files)):
        raise ValueError("Timing runtime differs from the tested build")
    for name in ("generate_data.py", "atlas_rgb.py", "scripts/atlas_media.py", "mod/StaticSceneGuard.cs"):
        if digest(candidate / name) != digest(RUNTIME / name):
            raise ValueError(f"Unexpected pipeline change in {name}")
    return candidate, profile


def setup():
    source = destination().parent / "jxl-d05-mm-v1"
    catalog = source / "catalog/stations.json"
    checksum = digest(catalog)
    if checksum != load(source/"complete.json")["catalog_sha256"]["stations.json"]:
        raise ValueError("Original catalog checksum mismatch")
    data = load(catalog)
    if data["source_sha256"] != digest(ATLAS/"atlas-index.csv"):
        raise ValueError("Original station index mismatch")
    plan = plan_for(data["stations"])
    pinned = ROOT/"started.json"
    if not pinned.exists():
        build_runtime(RUNTIME, static_scene=True)
    mod = RUNTIME/"mod/bin/x64/Release/DataGeneration.dll"
    record = dict(run=RUN, stations=4256, requested=len(plan), source_catalog_sha256=checksum,
                  conditions=[list(c) for c in CONDITIONS], static_scene=True, zero_wind=True,
                  media=list(atlas_media.JXL), mod_sha256=digest(mod), volume=storage.LOCAL,
                  template_sha256=digest(RUNTIME/"template.toml"),
                  rgb_sha256=digest(REPO/"atlas_rgb.py"), codec_sha256=digest(REPO/"scripts/atlas_media.py"))
    if pinned.exists():
        previous = load(pinned)
        if previous != dict(record, started=previous["started"]):
            raise ValueError("This run has different pinned inputs")
    else:
        if destination().exists() and any(destination().iterdir()):
            raise FileExistsError("Refusing to mix this run with another archive")
        save(ROOT/"stations.json", dict(source_sha256=data["source_sha256"],
                                        conditions=record["conditions"],stations=data["stations"]))
        save(pinned, dict(record, started=time.time()))
    send("catalog/plan", {p.name:p for p in (ROOT/"stations.json",pinned)})
    return plan


def check(pair, folder):
    rec = load(folder/"capture.json")
    qc, wind = rec["static_scene"], rec["wind"]
    if (rec["station_id"] != pair["station_id"] or rec["condition"] != pair["condition"]
            or rec["archived_center_offset_m"] > .02 or math.dist(rec["ground_center"],pair["baseline_center"]) > .02
            or len(rec["views"]) != 18 or len(rec["depth_projections"]) != 6
            or qc["samples"] != 6*1024**2 or qc["views"] != 18 or qc["frames"] < 18
            or wind["target_mps"] != 0 or wind["checks"] < 54 or not 0 <= wind["max_after_mps"] <= .001
            or atlas_media.media_names(rec) != atlas_media.JXL
            or rec["rgb_stitch"]["encoding"] != atlas_media.RGB_ENCODING
            or set(f.name for f in folder.iterdir()) != set(FILES)):
        raise ValueError(f"Unexpected static pair at {folder}")
    for v in rec["views"]:
        obs = v["observed"]
        weather = obs["weather"].upper()
        if (("RAIN" if weather == "RAINING" else weather) != pair["weather"]
                or obs["time"] != pair["clock"] + ":00"):
            raise ValueError(f"Unexpected capture conditions at {folder}")
    if any(digest(folder/name) != h for name,h in rec["sha256"].items()):
        raise ValueError(f"Corrupt media at {folder}")
    return rec


class Collection:
    def __init__(self, plan, atlas):
        self.plan, self.atlas = plan, atlas
        self.receipts = {}
        self.rgb_index = RGBIndex()
        self.failures = Counter(load(ROOT/"failures.json") if (ROOT/"failures.json").exists() else {})
        self.retry = {load(p)["pair"]["key"] for p in ROOT.glob("session-*/*-retry.json")}
        self.session, self.batch, self.last = None, [], 0
        self.started = load(ROOT/"started.json")["started"]
        for path in RECEIPTS.glob("station-*/*/receipt.json"):
            key = path.parent.relative_to(RECEIPTS).as_posix()
            r = load(path)
            if (r["volume"] != storage.LOCAL or key != r["relative"]
                    or r["station_id"] != plan[key]["station_id"] or set(r["sha256"]) != set(FILES)):
                raise ValueError(f"Unexpected receipt at {path}")
            self.register(key, r)

    def register(self, key, receipt):
        # Derive both sides again on resume. Never rewrite a published capture.
        self.receipts[key] = receipt
        for affected in self.rgb_index.add(key, receipt):
            self.receipts[affected].update(duplicate_rgb=True, needs_review=True)

    def status(self, state):
        self.last = time.monotonic()
        idx = None
        if self.session:
            try:
                idx = int((self.session/"active-row.txt").read_text(encoding="utf-8-sig"))
            except (ValueError,OSError):
                pass
        key = self.batch[idx]["key"] if idx is not None and 0 <= idx < len(self.batch) else None
        receipts = self.receipts.values()
        save_status(dict(state=state, pid=os.getpid(), updated=now(), started=self.started,
             requested=len(self.plan), archived=len(receipts), remaining=len(self.plan)-len(receipts),
             conditions=Counter(r["condition"] for r in receipts),
             splits=Counter(r["split"] for r in receipts), storage=storage.LOCAL,
             archived_bytes=sum(r["bytes"] for r in receipts),
             last_hour=sum(r["archived"] >= time.time()-3600 for r in receipts),
             review_count=sum(r["needs_review"] for r in receipts),
             stencil_retries=len(self.retry), errors=dict(self.failures),
             current_session=self.session.name if self.session else None, current_pair=key,
             current_pass=self.batch[0]["condition"] if self.batch else None))

    def archive(self, pair):
        key = pair["key"]
        folder = READY/key
        rec = check(pair,folder)
        hashes = dict(rec["sha256"], **{"capture.json":digest(folder/"capture.json")})
        if key not in self.receipts:
            hud = hud_repetition(atlas_media.read_rgb(folder/atlas_media.JXL[0]))
            receipt = send(key, {name:folder/name for name in FILES})
            if hashes != receipt["sha256"]:
                raise ValueError(f"Readback differs for {key}")
            receipt.update(station_id=pair["station_id"], split=pair["split"], condition=pair["condition"],
                           archived=time.time(), captured=rec["completed"], session=rec["session"],
                           wind=rec["wind"], offset_m=rec["archived_center_offset_m"], hud=hud,
                           flagged_samples=rec["static_scene"]["flagged_pixels"],
                           needs_review=rec["needs_review"] or hud["suspect"])
            profile = ROOT / rec["session"] / "timing-profile.json"
            if profile.is_file():
                receipt["timing_profile"] = load(profile)["name"]
            path = RECEIPTS/key/"receipt.json"
            path.parent.mkdir(parents=True,exist_ok=True)
            if self.rgb_index.matches_other_station(receipt):
                receipt.update(duplicate_rgb=True, needs_review=True)
            save(path,receipt)
            self.register(key, receipt)
            event(f"Verified {key} on {storage.LOCAL}, review={receipt['needs_review']}")
        elif self.receipts[key]["sha256"] != hashes:
            raise ValueError(f"Existing receipt differs for {key}")
        else:
            storage.verify(destination()/key,hashes)
        if folder.resolve().parent.parent != READY.resolve():
            raise ValueError("Invalid staging folder")
        for name in (*atlas_media.JXL,"capture.json"):
            (folder/name).unlink()
        folder.rmdir()
        self.status("capturing" if self.session else "draining queue")

    def watch(self, session):
        if time.monotonic()-self.last < 10:
            return
        paused = (session/".battery-pause").exists()
        self.status("battery pause" if paused else "capturing" if (session/"active-row.txt").exists()
                    else "starting Story Mode")
        if shutil.disk_usage(ROOT).free < 6*GIB or shutil.disk_usage(destination()).free < 2*GIB:
            raise OSError("Insufficient working space")
        script = self.atlas.GAME/"ScriptHookVDotNet.log"
        if (script.exists() and script.stat().st_mtime > session.stat().st_ctime
                and "Aborted script DataGeneration." in self.atlas.tail(script)):
            raise RuntimeError("Game script aborted")

    def capture(self):
        atlas = self.atlas
        runtime, profile = capture_runtime()
        atlas.RUNTIME = runtime
        session = prepare(self.batch,runtime,static_scene=True)
        if profile is not None:
            save(session / "timing-profile.json", profile)
            event(f"Using {profile['name']} for {session.name}")
        cfg = tomllib.loads((session/"config.local.toml").read_text())
        if not (all(cfg["Generation"][k] for k in ("StaticScene","ZeroWind","MapPanoramasGroundOnly",
                                                  "GenerateStencil","GenerateDepth","GenerateRGB"))
                and cfg["Panorama"]["AtlasFormat"] == "jxl"):
            raise ValueError("Incorrect runtime settings")
        self.session = atlas.ROOT = session
        event(f"Begin {session.name}: {len(self.batch)} from {self.batch[0]['key']}")
        self.status("starting Story Mode")
        try:
            worker = start(session,atlas)
            try:
                monitor(session, READY, runtime, worker, self.archive, self.watch)
            finally:
                game = atlas.owned_game(session)
                if game:
                    game.Terminate()
                worker.wait(timeout=480)
                scratch = (session/"ground-view-pano").resolve()
                if scratch.parent != session.resolve() or session.resolve().parent != ROOT.resolve():
                    raise ValueError("Unexpected scratch path")
                for file in scratch.iterdir():
                    if file.is_file():
                        file.unlink()
        finally:
            for p in session.glob("*-retry.json"):
                self.retry.add(load(p)["pair"]["key"])
            if not atlas.api().Win32_Process(Name="GTA5.exe"):
                atlas.restore_deployment()
                save(session/"closed.json",dict(time=time.time()))

    def finish(self):
        self.status("verifying all receipts")
        base = destination()
        if self.receipts.keys() != self.plan.keys():
            raise ValueError("Archive coverage mismatch")
        for i,(key,rec) in enumerate(self.receipts.items(),1):
            storage.verify(base/key,rec["sha256"])
            if i%500 == 0:
                event(f"Read back {i}/{len(self.plan)} pairs")
                self.status("verifying all receipts")
        summary = dict(verified=len(self.receipts), volume=storage.LOCAL,
                       review=[k for k,r in self.receipts.items() if r["needs_review"]],
                       bytes=sum(r["bytes"] for r in self.receipts.values()))
        save(ROOT/"index.json",self.receipts)
        save(ROOT/"verification.json",summary)
        send("catalog/results",{f:ROOT/f for f in ("index.json","verification.json")})
        save(ROOT/"complete.json",summary)
        self.status("complete")
        event("Final readback complete")

    def run(self):
        errors = 0
        while True:
            self.session, self.batch = None, []
            if STOP.exists():
                self.status("paused after batch")
                return
            try:
                if shutil.disk_usage(destination()).free < 2*GIB or shutil.disk_usage(ROOT).free < 8*GIB:
                    raise OSError("Low space on archive or temporary drive")
                for file in list(READY.glob("station-*/*/capture.json")):
                    self.archive(self.plan[file.parent.relative_to(READY).as_posix()])
                if len(self.receipts) == len(self.plan):
                    return self.finish()
                if self.atlas.api().Win32_Process(Name="GTA5.exe"):
                    self.status("waiting for an existing GTA session")
                    time.sleep(30)
                    continue
                self.batch = next_batch(self.plan,self.receipts,self.failures,self.retry)
                if not self.batch:
                    self.status("unresolved pairs need review")
                    return
                self.capture()
                errors = 0
            except Exception as exc:
                event(traceback.format_exc())
                # Storage errors are retried without charging a failure to the station.
                if self.session and not isinstance(exc,OSError):
                    row = self.session/"active-row.txt"
                    index = row.read_text(encoding="utf-8-sig").strip() if row.exists() else ""
                    if index.isdigit() and int(index)<len(self.batch):
                        key = self.batch[int(index)]["key"]
                        if key not in self.receipts:
                            self.failures[key] += 1
                            save(ROOT/"failures.json",dict(self.failures))
                errors += 1
                self.status("waiting for local storage" if isinstance(exc,OSError) else "retrying capture")
                time.sleep(min(900,30*2**min(5,errors-1)))


def main():
    sys.path.insert(0,str(REPO/"data/atlas-ops"))
    import atlas
    locks = [atlas.singleton(name) for name in ("Capture","GroundAugmentationPilot","Augmentation20261211")]
    if not all(locks):
        raise RuntimeError("Another atlas controller is running")
    # Use the volume-checked writer in this process only, without its remote routes.
    storage.SUBDIR = Path("GTAGeo-data/road-runs/20m") / RUN
    os.environ["GTAGEO_ATLAS_FORMAT"] = "jxl"
    atlas.RUNTIME = RUNTIME
    READY.mkdir(parents=True,exist_ok=True)
    if (ROOT/"complete.json").exists():
        return
    plan = setup()
    run = Collection(plan,atlas)
    event(f"Loaded {len(plan)} pairs, {len(run.receipts)} already verified")
    run.run()


if __name__ == "__main__":
    main()
