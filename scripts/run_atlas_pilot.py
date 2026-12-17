"""Run the 8 x 16 ground panorama pilot on the O16W atlas installation."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import atlas_media

REPO = Path(__file__).resolve().parents[1]
ATLAS = Path(os.environ["LOCALAPPDATA"]) / "GTAGeo/atlas-20m"
WORK = ATLAS.with_name("augmentation-pilot-20261211")
RUNTIME = WORK / "runtime"
OUTPUT = Path.home() / "Documents/GTAV/augmentation-pilot-20261211"
IDS = (
    "559.12~559.14@20/0", "463.622~463.647@20/21", "465.188~465.180@20/19",
    "522.81~522.78@20/46", "400.516~400.529@20/1", "401.374~401.382@20/0",
    "650.68~650.59@20/246", "560.166~560.168@20/5",
)
TIMES = ("11:00", "06:30", "18:30", "22:00")
WEATHER = ("EXTRASUNNY", "OVERCAST", "RAIN", "FOGGY")
POSE_TOLERANCE_M = .02


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def baseline_directory(source):
    path = Path(source["path"])
    if path.suffix == ".zip":
        return ATLAS / "spool" / path.parent.name
    if path.name == "run-02":
        return ATLAS.parent / "road-runs/whispymound-02/capture"
    return path


def build_runtime(runtime=RUNTIME, *, static_scene=False):
    """Build in a private copy of the signed-off atlas runtime."""
    import tomllib
    patches = [REPO / "scripts/atlas-conditions.patch"]
    if static_scene:
        patches.append(REPO / "scripts/atlas-static.patch")
    controls = REPO / "scripts/CaptureConditions.cs"
    if not runtime.is_dir():
        runtime.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=runtime.parent) as temp:
            new = Path(temp) / "runtime"
            shutil.copytree(ATLAS / "runtime", new)
            for patch in patches:
                subprocess.run(["git", "apply", "--ignore-space-change", str(patch)], cwd=new, check=True)
            shutil.copy2(controls, new / "mod")
            new.rename(runtime)
    # Reject a mixed or stale source tree before building or deploying it.
    # The static extension touches the same context as the conditions patch.
    # The first static pilot predates the wind option. Validate its existing
    # patches before upgrading the private copy, leaving the signed-off tree intact.
    wind_patch = REPO / "scripts/atlas-zero-wind.patch"
    if static_scene and "public bool ZeroWind " in (runtime / "mod/DataGenerator.cs").read_text(encoding="utf-8"):
        patches.append(wind_patch)
    with tempfile.TemporaryDirectory(dir=runtime.parent) as check:
        target = Path(check) / "mod"
        target.mkdir()
        for name in ("DataGenerator.cs", "DataGeneration.csproj"):
            shutil.copy2(runtime / "mod" / name, target)
        for patch in reversed(patches):
            subprocess.run(["git", "apply", "--reverse", "--ignore-space-change", str(patch)],
                           cwd=check, check=True)
    if static_scene:
        if wind_patch not in patches:
            subprocess.run(["git", "apply", "--ignore-space-change", str(wind_patch)], cwd=runtime, check=True)
        shutil.copy2(REPO / "scripts/StaticSceneGuard.cs", runtime / "mod")
    shutil.copy2(controls, runtime / "mod/CaptureConditions.cs")
    paths = tomllib.loads((runtime / "template.toml").read_text())["Paths"]
    builder = Path(os.path.expandvars(paths["VS"])) / "MSBuild/Current/Bin/MSBuild.exe"
    subprocess.run([str(builder), str(runtime / "mod/DataGeneration.csproj"), "/nologo", "/v:quiet",
                    "/p:Configuration=Release", "/p:Platform=x64", "/p:GTAVDir=" + paths["GTAV"]], check=True)


def is_published(pair):
    dest = OUTPUT / pair["station"] / pair["condition"]
    previous = dest.with_suffix(".previous")
    if previous.exists() and not dest.exists():
        previous.rename(dest)
    if not dest.exists():
        return False
    record = load(dest / "capture.json")
    if (record["station_id"] != pair["station_id"] or record["condition"] != pair["condition"]
            or {p.name for p in dest.iterdir()} != {"capture.json", *atlas_media.media_names(record)}
            or any(digest(dest / name) != checksum for name, checksum in record["sha256"].items())):
        raise ValueError(f"Invalid previously published pair: {dest}")
    return record["archived_center_offset_m"] <= POSE_TOLERANCE_M


def manifest():
    index = ATLAS / "atlas-index.csv"
    if digest(index) != load(ATLAS / "unstarred-atlas-signoff.json")["planner_index"]["inventory_sha256"]:
        raise ValueError("Baseline atlas index differs from sign-off")
    with index.open(encoding="utf-8-sig", newline="") as f:
        sources = list(csv.DictReader(f))
    catalog = load(ATLAS / "catalog.json")
    stations = []
    for i, sid in enumerate(IDS, 1):
        refs = [r for r in sources if r["station_id"] == sid]
        if not refs or any(r["split"] != "train" or r["status"] != "verified" for r in refs):
            raise ValueError(sid)
        source = refs[0]
        prefix = source["capture_prefix"]
        directory = baseline_directory(source)
        if source["path"].endswith(".zip"):
            qc = load(directory / "qc" / (prefix + ".json"))
        else:
            qc = next(s for s in load(directory / "verification-summary.json")["stations"]
                      if s["station"] == prefix)
        stations.append(dict(station_id=sid, station=f"station-{i:02d}", road=catalog[sid]["road"],
                             xyz=catalog[sid]["xyz"], baseline_center=qc["camera_centers_ground_aerial"][0],
                             baseline=refs))
    pairs = [dict(s, clock=t, weather=w, condition=t.replace(":", "") + "-" + w.lower())
             for t in TIMES for w in WEATHER for s in stations]
    dest = OUTPUT / "manifest.json"
    if dest.exists() and load(dest) != pairs:
        raise ValueError("Existing pilot manifest differs")
    if not dest.exists():
        save(dest, pairs)
    return pairs


def configure_media(runtime, template):
    """Keep both prebuilt and newly created private capture runtimes on the same codec."""
    mode = os.environ.get("GTAGEO_ATLAS_FORMAT", "jxl").lower()
    if mode not in ("jxl", "legacy"):
        raise ValueError("GTAGEO_ATLAS_FORMAT must be jxl or legacy")
    if mode == "legacy":
        return template
    if runtime.resolve() == (ATLAS / "runtime").resolve():
        raise ValueError("Use a private augmentation runtime, not the baseline runtime")
    atlas_media.tool("cjxl")
    atlas_media.tool("djxl")
    # The pinned worker used the requested JPEG path as its result even if the
    # stitcher selected another format. Patch only the private copy.
    worker = runtime / "generate_data.py"
    if "if write_if_enabled(CONFIG, cubemap_file_paths, pano_file_path):" in worker.read_text(encoding="utf-8"):
        subprocess.run(["git", "apply", "--ignore-space-change", str(REPO / "scripts/atlas-media.patch")],
                       cwd=runtime, check=True)
    for name in ("atlas_rgb.py", "scripts/atlas_media.py"):
        src, dst = REPO / name, runtime / name
        if not dst.exists() or digest(src) != digest(dst):
            dst.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=dst.parent) as scratch:
                copy = Path(scratch) / dst.name
                shutil.copy2(src, copy)
                copy.replace(dst)
    if template.count("[Panorama]") != 1:
        raise ValueError("Missing or duplicate Panorama configuration")
    return template.replace("[Panorama]", '[Panorama]\nAtlasFormat = "jxl"')


def prepare(pairs, runtime=RUNTIME, *, static_scene=False):
    template = configure_media(runtime, (runtime / "template.toml").read_text())
    session = runtime.parent / ("session-" + str(time.time_ns()))
    for sub in ("logs", "ground-view-pano"):
        (session / sub).mkdir(parents=True)
    import tomllib
    old = tomllib.loads(template)["Paths"]["Data"]
    config = template.replace(old, session.as_posix()).replace("[Generation]", "[Generation]\nMapPanoramasGroundOnly = true")
    if static_scene:
        settings = "StaticScene = true"
        if "ZeroWind" not in tomllib.loads(template)["Generation"]:
            settings += "\nZeroWind = true"
        config = config.replace("[Generation]", "[Generation]\n" + settings)
        if not tomllib.loads(config)["Generation"]["GenerateStencil"]:
            raise ValueError("The static pilot needs stencil readback for validation")
    else:
        config = config.replace("GenerateStencil = true", "GenerateStencil = false")
    (session / "config.local.toml").write_text(config, encoding="utf-8")
    with (session / "render_targets.csv").open("w", newline="") as targets, (
            session / "capture-conditions.csv").open("w", newline="") as conditions:
        target = csv.writer(targets, delimiter=";")
        env = csv.writer(conditions, delimiter=";")
        target.writerow("setting x y z rot_x rot_y rot_z fov rendered".split())
        env.writerow(("prefix", "time", "weather", "camera_x", "camera_y", "camera_z"))
        for i, p in enumerate(pairs):
            target.writerow(("urban", *p["xyz"], 0, 0, 0, 50, False))
            env.writerow((f"urban_{i:07}", p["clock"], p["weather"], *p["baseline_center"]))
    save(session / "pairs.json", pairs)
    return session


def start(session, atlas):
    if atlas.api().Win32_Process(Name="GTA5.exe"):
        raise RuntimeError("Another GTA session is running")
    atlas.deploy(session)
    with (session / "logs/launcher.log").open("ab") as log:
        worker = subprocess.Popen([sys.executable, "-u", atlas.RUNTIME / "generate_data.py", "--capture-map",
                                   "--startup-timeout", "420"], cwd=session, stdout=log,
                                  stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
    save(session / "launch.json", dict(pid=worker.pid, time=time.time()))
    return worker


def run(limit):
    sys.path.insert(0, str(REPO / "data/atlas-ops"))
    import atlas
    atlas.RUNTIME = RUNTIME
    lock = atlas.singleton("GroundAugmentationPilot")
    if not lock:
        raise RuntimeError("Pilot already active")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    pairs = [p for p in manifest() if not is_published(p)]
    if not pairs:
        return
    build_runtime()
    session = prepare(pairs[:limit])
    atlas.ROOT = session
    print(session, flush=True)
    try:
        worker = start(session, atlas)
        from verify_pilot_panoramas import monitor
        try:
            monitor(session, OUTPUT, RUNTIME, worker)
        finally:
            game = atlas.owned_game(session)
            if game:
                game.Terminate()
            worker.wait(timeout=480)
            # All writers have stopped. Discard this session's transient inputs, including failed rows.
            scratch = (session / "ground-view-pano").resolve()
            if scratch.parent != session.resolve() or session.resolve().parent != WORK.resolve():
                raise ValueError(f"Unexpected working directory: {scratch}")
            for file in scratch.iterdir():
                if file.is_file():
                    file.unlink()
    finally:
        if not atlas.api().Win32_Process(Name="GTA5.exe"):
            atlas.restore_deployment()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, choices=range(1, 129), default=128, metavar="1..128")
    run(parser.parse_args().limit)
