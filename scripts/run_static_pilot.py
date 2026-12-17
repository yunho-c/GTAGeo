"""O16W static-scene pilot. One bounded retry for stencil hits, no full-atlas mode."""
from datetime import datetime
import os
from pathlib import Path
import shutil
import sys
import time

import atlas_media
from run_atlas_pilot import ATLAS, REPO, build_runtime, digest, load, prepare, save, start
from verify_pilot_panoramas import monitor

WORK = ATLAS.parent / "static-pilot-20261216"
RUNTIME = WORK / "runtime"
OUTPUT = Path.home() / "Documents/GTAV/static-pilot-20261216"
SOURCE = Path("E:/GTAGeo-data/road-runs/20m/jxl-d05-mm-v1")
CONDITIONS = (
    ("daylight", "11:00", "EXTRASUNNY"), ("0630-foggy", "06:30", "FOGGY"),
    ("1830-rain", "18:30", "RAIN"), ("2200-overcast", "22:00", "OVERCAST"),
)
# Original pilot stations, known occlusions and a mix of roads, with no test-set tuning.
IDS = (28, 1, 3000, 3053, 843, 518, 1809, 438, 2955, 1175, 2235, 73,
       11, 2054, 2608, 3159, 1694, 1012, 2178, 2686, 2803, 1778, 1291,
       1654, 715, 2407, 1411, 273, 3644, 3951, 2463, 3235)


def manifest():
    catalog = SOURCE / "catalog/stations.json"
    if digest(catalog) != load(SOURCE / "complete.json")["catalog_sha256"]["stations.json"]:
        raise ValueError("Atlas station catalog has changed")
    stations = load(catalog)["stations"]
    rows = []
    for condition, clock, weather in CONDITIONS:
        for number in IDS:
            s = stations[number - 1]
            key = s["station"]
            if key != f"station-{number:05d}" or s["split"] != "train":
                raise ValueError(key)
            ref = ("daylight/" + key if condition == "daylight"
                   else f"augmentation-20261211/{key}/{condition}")
            old = load(SOURCE / ref / "capture.json")
            if (old["station_id"] != s["station_id"] or old["condition"] != condition
                    or old["archived_center_offset_m"] > .02):
                raise ValueError(ref)
            rows.append(dict(station=key, station_id=s["station_id"], xyz=s["xyz"],
                             baseline_center=s["baseline_center"], road=s["road"], split=s["split"],
                             condition=condition, clock=clock, weather=weather, static_scene=True,
                             original=ref, original_record_sha256=digest(SOURCE / ref / "capture.json")))
    if len({(r["station"], r["condition"]) for r in rows}) != 128:
        raise ValueError("Incomplete static pilot")
    return rows


def directory(pair):
    return OUTPUT / pair["station"] / pair["condition"]


def existing(pair):
    folder = directory(pair)
    if not folder.exists():
        return False
    meta = load(folder / "capture.json")
    if (meta["station_id"] != pair["station_id"] or meta["condition"] != pair["condition"]
            or meta["static_scene"]["views"] != 18 or meta["archived_center_offset_m"] > .02
            or (meta["requested_clock"], meta["requested_weather"]) != (pair["clock"], pair["weather"])
            or atlas_media.media_names(meta) != atlas_media.JXL
            or {p.name for p in folder.iterdir()} != {"capture.json", *atlas_media.JXL}
            or any(digest(folder / k) != v for k,v in meta["sha256"].items())):
        raise ValueError(f"Unexpected existing pair in {folder}")
    return True


def capture(atlas, pairs):
    session = prepare(pairs, RUNTIME, static_scene=True)
    atlas.ROOT = session
    print("Launching", session, len(pairs), flush=True)
    def watch(path):
        log = atlas.GAME / "ScriptHookVDotNet.log"
        if log.exists() and log.stat().st_mtime > path.stat().st_ctime:
            if "Aborted script DataGeneration." in atlas.tail(log):
                shutil.copy2(log, path / "logs/abort.log")
                raise RuntimeError("Script aborted")
        if shutil.disk_usage(path).free < 5 * 2**30:
            raise OSError("Staging space low")
    try:
        worker = start(session, atlas)
        try:
            monitor(session, OUTPUT, RUNTIME, worker, check_progress=watch)
        finally:
            game = atlas.owned_game(session)
            if game:
                game.Terminate()
            worker.wait(timeout=480)
            scratch = (session / "ground-view-pano").resolve()
            if scratch.parent != session.resolve() or session.resolve().parent != WORK.resolve():
                raise ValueError("Unexpected scratch path")
            for file in scratch.iterdir():
                if file.is_file():
                    file.unlink()
            shutil.copy2(atlas.GAME / "ScriptHookVDotNet.log", session / "logs/script.log")
    finally:
        if not atlas.api().Win32_Process(Name="GTA5.exe"):
            atlas.restore_deployment()
            save(session / "closed.json", dict(time=time.time(), local=datetime.now().astimezone().isoformat()))


def run():
    sys.path.insert(0, str(REPO / "data/atlas-ops"))
    import atlas
    atlas.RUNTIME = RUNTIME
    lock = atlas.singleton("GroundAugmentationPilot")
    if not lock or atlas.api().Win32_Process(Name="GTA5.exe"):
        raise RuntimeError("Another capture or GTA session is active")
    os.environ["GTAGEO_ATLAS_FORMAT"] = "jxl"
    rows = manifest()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    pinned = OUTPUT / "manifest.json"
    if pinned.exists() and load(pinned) != rows:
        raise ValueError("Existing static pilot differs from this plan")
    save(pinned, rows)
    build_runtime(RUNTIME, static_scene=True)
    for iteration in range(2):
        retry = {load(p)["pair"]["original"] for p in WORK.glob("session-*/*-retry.json")}
        pending = [dict(p, attempt=2 if p["original"] in retry else 1) for p in rows if not existing(p)]
        if not pending:
            break
        capture(atlas, pending)
    if not all(existing(p) for p in rows):
        raise RuntimeError("Missing pilot captures")
    print("Finished all 128 static pairs", flush=True)


if __name__ == "__main__":
    run()
