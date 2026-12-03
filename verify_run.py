"""Verify Whispymound perspective files and decode all four final images for each station."""
import csv
from contextlib import contextmanager
from threading import Event, Thread
import json
import math
import os
import sys
import time
from pathlib import Path

os.environ["OPENCV_IO_ENABLE_OPENEXR"] = "1"
import cv2
import numpy as np

ROOT = Path.cwd()
from verify_station import verify
from export_metric_depth import export_station
from utils import load_config


def write_json(path, value):
    tmp = path.with_suffix(".writing")
    tmp.write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def rows(name):
    with (ROOT / name).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def final_images(prefix, config):
    size = config["Generation"]["Resolution"]
    result = {}
    for directory, mode, suffix, shape in (
        (config["Paths"]["DataGroundViewPano"], "ground", "_range_m.exr", (2 * size, 4 * size)),
        (config["Paths"]["DataAerialView"], "overhead", "_z_m.exr", (size, size)),
    ):
        directory = Path(directory)
        if directory.is_relative_to(ROOT):
            directory = directory.relative_to(ROOT)
        color = Path(directory) / (prefix + "_rgb.jpg")
        depth = Path(directory) / (prefix + suffix)
        rgb = cv2.imread(str(color), cv2.IMREAD_UNCHANGED)
        if rgb is None or rgb.shape != (*shape, 3) or rgb.dtype != np.uint8 or rgb.std() <= 1:
            raise ValueError(f"Invalid RGB {color}")
        metres = cv2.imread(str(depth), cv2.IMREAD_UNCHANGED)
        if (metres is None or metres.shape != shape or metres.dtype != np.float32
                or not np.isfinite(metres).all() or np.min(metres) < 0 or np.max(metres) <= 0):
            raise ValueError(f"Invalid metric depth {depth}")
        result[mode] = dict(rgb=color.as_posix(), depth_m=depth.as_posix(), width=shape[1], height=shape[0],
                            positive_depth_pixels=int(np.count_nonzero(metres > 0)), max_m=float(metres.max()))
    return result


def recover_panorama(config, prefix):
    """Rebuild a missing or undecodable stitch from its completed perspective views."""
    import panorama_projection_toolkit as ppt
    from panorama_cache import load_panorama_face, stitch
    ground = Path(config["Paths"]["DataGroundViewPano"])
    headings = config["Panorama"]["PanoramaHeadings"]
    changed = False
    for suffix, wanted in (("_rgb.jpg", headings), ("_depth.exr", headings[:6]), ("_stencil.png", headings[:6])):
        path = ground/(prefix+suffix)
        try:
            image = ppt.load_image(str(path))
        except (ValueError, OSError, cv2.error):
            image = None
        size = config["Generation"]["Resolution"]
        if image is not None and image.shape[:2] == (2 * size, 4 * size):
            continue
        faces = [load_panorama_face(ground/(prefix+h+suffix)) for h in wanted]
        tmp = path.with_name(path.stem+".repair"+path.suffix)
        ppt.save_image(str(tmp), stitch(faces))
        tmp.replace(path)
        changed = True
    return changed


def verify_checkpoint(live=False):
    plan = json.loads((ROOT / "plan.json").read_text())["stations"]
    config_file = os.environ.get("GTAGEO_VERIFICATION_CONFIG")
    config = load_config(Path(config_file)) if config_file else load_config()
    qc = ROOT / "qc"
    qc.mkdir(exist_ok=True)
    reports = []
    for i, (station, target) in enumerate(zip(plan, rows("render_targets.csv"), strict=True)):
        prefix = station["capture_prefix"]
        if target["rendered"].lower() != "true":
            continue
        xyz = [float(target[k]) for k in ("x", "y", "z")]
        if math.dist(xyz, station["xyz"]) > 0.02 or prefix != f"{target['setting'].lower()}_{i:07d}":
            raise ValueError(f"Planner and target CSV disagree at {prefix}")
        report = qc / (prefix + ".json")
        if report.is_file():
            data = json.loads(report.read_text())
            if data["planner_station"] != station["id"]:
                raise ValueError(f"Station ID mismatch in {report}")
        else:
            if live:
                print(f"Starting verification {prefix} {time.time():.6f}", flush=True)
            try:
                result = verify(i, config=config)
            except (ValueError, AssertionError, OSError, cv2.error):
                if live or not recover_panorama(config, prefix):
                    raise
                result = verify(i, config=config)
            export_station(config, prefix)
            center = result["camera_centers_ground_aerial"][0]
            data = dict(result, planner_station=station["id"], planned_road_xyz=xyz,
                        planned_eye_z=station["planned_eye_z"], horizontal_offset_m=math.dist(center[:2], xyz[:2]),
                        vertical_offset_m=center[2]-station["planned_eye_z"], **final_images(prefix, config))
            write_json(report, data)
            print("Verified", station["id"], prefix, f"{time.time():.6f}", flush=True)
        reports.append(data)
    if len(reports) == len(plan):
        names = [r["file"].replace("\\", "/") for r in rows("metadata.csv")]
        ground = Path(config["Paths"]["DataGroundViewPano"]).name
        aerial = Path(config["Paths"]["DataAerialView"]).name
        expected = {f"{ground}/{s['capture_prefix']}{h}" for s in plan for h in config["Panorama"]["PanoramaHeadings"]}
        expected.update(f"{aerial}/{s['capture_prefix']}" for s in plan)
        if len(names) != len(expected) or set(names) != expected:
            raise ValueError("Perspective metadata differs from the plan")
        for r in reports:
            decoded = final_images(r["station"], config)
            if any(decoded[k] != r[k] for k in decoded):
                raise ValueError(f"Final files changed after verification for {r['station']}")
        write_json(ROOT / "verification-summary.json", dict(route=plan[0]["road"], station_count=len(plan),
                   final_images=4*len(plan), perspective_metadata_entries=len(names),
                   verified_at_local=time.strftime("%Y-%m-%dT%H:%M:%S%z"), stations=reports))
        print("Signed off", len(plan), "stations", flush=True)
        return True
    return False


@contextmanager
def verification_lock():
    # The monitor may run the offline verifier while a live checkpoint is being exported.
    import msvcrt
    (ROOT / "qc").mkdir(exist_ok=True)
    with (ROOT / "qc" / "verification.lock").open("a+b") as lock:
        lock.seek(0)
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno not in (13, 36): raise
                time.sleep(0.25)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def watch():
    stop = Event()
    def wait_for_launcher():
        while os.read(sys.stdin.fileno(), 1):
            pass
        stop.set()
    Thread(target=wait_for_launcher, daemon=True).start()
    previous = None
    while not stop.is_set():
        stamp = (ROOT / "render_targets.csv").stat().st_mtime_ns
        if previous != stamp:
            try:
                with verification_lock():
                    if verify_checkpoint(live=True):
                        return
                previous = stamp
            except (ValueError, OSError, AssertionError, KeyError, cv2.error) as error:
                # The game may be replacing its checkpoint or a serial stitch may still be draining.
                print("Checkpoint waiting:", repr(error), flush=True)
                stop.wait(2)
        stop.wait(0.25)
    with verification_lock():
        verify_checkpoint()


if __name__ == "__main__":
    if sys.argv[1:] == ["--watch"]:
        watch()
    else:
        with verification_lock():
            verify_checkpoint()
