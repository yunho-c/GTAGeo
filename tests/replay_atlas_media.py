"""Replay real ground views through a temporary O16W controller and local archive. No GTA or SSH."""
import os
import csv
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_atlas_augmentation as run
import run_atlas_pilot as pilot
import verify_pilot_panoramas as verify
import atlas_media
import cv2
import numpy as np


def replay(archive, runtime, index, mode, plan):
    with zipfile.ZipFile(archive) as z:
        station = json.loads(z.read("station.json"))
        prefix = station["capture_prefix"]
        ground_path = "ground-view-pano/" + prefix
        camera = json.loads(z.read(ground_path + "_N_camera.json"))
        center = np.array(camera["camera_to_world"])[:3, 3].tolist()
        key = f"station-{index:05}/1100-extrasunny"
        pair = dict(station_id=station["id"], station=key.split("/")[0], condition=key.split("/")[1],
                    baseline_center=center, xyz=station["xyz"], weather="EXTRASUNNY", clock="11:00",
                    key=key, split=station["associations"][0]["split"])
        session = pilot.prepare([pair], runtime)
        ground = session / "ground-view-pano"
        config = tomllib.loads((session / "config.local.toml").read_text())
        heads = config["Panorama"]["PanoramaHeadings"]
        for h in heads:
            suffixes = ["_camera.json", "_rgb.jpg"]
            if h in heads[:6]:
                suffixes += ["_projection.json", "_depth.exr"]
            for suffix in suffixes:
                (ground / (prefix + h + suffix)).write_bytes(z.read(ground_path + h + suffix))
        # Daylight stations predate the frozen clock. Adapt just the condition fields in the test fixture.
        rows = csv.DictReader(io.StringIO(z.read("metadata.csv").decode("utf-8-sig")), delimiter=";")
        with (session / "metadata.csv").open("w", newline="") as f:
            out = csv.DictWriter(f, fieldnames=rows.fieldnames, delimiter=";")
            out.writeheader()
            for row in rows:
                if Path(row["file"]).name.startswith(prefix + "_"):
                    out.writerow(dict(row, time="11:00:00", weather="EXTRASUNNY"))
        reference = cv2.imdecode(np.frombuffer(z.read(ground_path + "_range_m.exr"), np.uint8), -1)
        original_bytes = z.getinfo(ground_path + "_range_m.exr").file_size
    command = ("import sys; sys.path.insert(0,sys.argv[1]); from generate_data import process_cubemaps; "
               "from pathlib import Path; p=process_cubemaps(Path(sys.argv[2]),18); assert p.is_file()")
    start = time.perf_counter()
    subprocess.run([sys.executable, "-c", command, str(runtime), str(ground / (prefix + heads[-1] + "_rgb.jpg"))],
                   cwd=session, check=True, timeout=120)
    stage = run.SPOOL / key
    if mode == "fallback":
        # The integer format cannot retain either of these positive returns.
        reference[0, :2] = [.0001, 17000]
        with patch("panorama_cache.stitch", return_value=reference):
            verify.publish(session, run.SPOOL, pair, prefix, heads)
    else:
        verify.publish(session, run.SPOOL, pair, prefix, heads)
    duration = time.perf_counter() - start
    assert pilot.is_published(pair)
    assert not list(ground.iterdir())
    meta = run.check_record(pair, stage)
    names = atlas_media.media_names(meta)
    assert names == {"jxl": atlas_media.JXL, "legacy": atlas_media.LEGACY, "fallback": atlas_media.FALLBACK}[mode]
    plan[key] = pair
    writer = run.Archive(plan)
    try:
        writer.tasks[0][1].result(timeout=60)
        writer.poll()
        writer.audit()
        writer.release(key)
    finally:
        writer.pool.shutdown()
    assert not stage.exists()
    dest = run.storage.root(run.storage.LOCAL) / key
    bgr, depth = atlas_media.read_pair(dest)
    assert np.array_equal(depth == 0, reference == 0)
    err = np.abs(depth - reference)
    if mode == "jxl":
        assert np.array_equal(depth, atlas_media.unpack_range(atlas_media.pack_range(reference)))
    else:
        assert np.array_equal(reference, depth)
    print(json.dumps(dict(station=station["id"], mode=mode, seconds=round(duration, 3),
                         rgb=(dest/names[0]).stat().st_size, range_bytes=(dest/names[1]).stat().st_size,
                         range_original=original_bytes, max_mm=float(err.max())*1000,
                         positive=int(np.count_nonzero(depth)), rgb_mean=float(bgr.mean()))), flush=True)


def main(paths):
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        runtime = base / "runtime"
        runtime.mkdir()
        for f in [*run.RUNTIME.glob("*.py"), run.RUNTIME / "template.toml"]:
            shutil.copy2(f, runtime)
        shutil.copytree(run.RUNTIME / "tests", runtime / "tests", ignore=shutil.ignore_patterns("__pycache__"))
        sys.path.insert(0, str(runtime))
        try:
            spool = base / "ready"
            spool.mkdir()
            pilot.save(base / "pilot-seeds.json", {})
            with (patch.multiple(run, ROOT=base, RECEIPTS=base/"receipts", SPOOL=spool, ROUTES=(run.storage.LOCAL,)),
                  patch.object(run.storage, "root", return_value=base/"archive"), patch.object(pilot, "OUTPUT", spool)):
                plan = {}
                for i, archive in enumerate(paths):
                    replay(archive, runtime, i, "jxl", plan)
                replay(paths[0], runtime, len(paths), "fallback", plan)
                with patch.dict(os.environ, GTAGEO_ATLAS_FORMAT="legacy"):
                    replay(paths[0], runtime, len(paths) + 1, "legacy", plan)
        finally:
            sys.path.remove(str(runtime))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Pass one or more O16W station ZIPs")
    main(sys.argv[1:])
