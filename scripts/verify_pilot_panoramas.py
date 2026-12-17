"""Verify each checkpoint and publish just its stitched RGB and metric range."""
import csv
import io
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from contextlib import closing

os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")
import cv2
import numpy as np

import atlas_media
from run_atlas_pilot import POSE_TOLERANCE_M, digest, load, save


def read_rows(path):
    import pywintypes
    import win32file
    share = win32file.FILE_SHARE_READ | win32file.FILE_SHARE_WRITE | win32file.FILE_SHARE_DELETE
    deadline = time.monotonic() + 10
    while True:
        try:
            with closing(win32file.CreateFile(str(path), win32file.GENERIC_READ, share, None,
                                              win32file.OPEN_EXISTING, 0, None)) as handle:
                size = win32file.GetFileSize(handle)
                data = win32file.ReadFile(handle, size)[1] if size else b""
            return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), delimiter=";"))
        except pywintypes.error as exc:
            if exc.winerror not in (2, 32, 33) or time.monotonic() >= deadline:
                raise
            time.sleep(.05)


def stencil_channel(data):
    # RenderDoc's single-channel PNG export can replicate the stencil into RGB.
    # Never average class IDs or accept coloured images.
    if data is None or data.dtype != np.uint8 or data.shape[:2] != (1024, 1024):
        raise ValueError("Expected a 1024-square byte stencil")
    if data.ndim == 2:
        return data
    if (data.ndim == 3 and data.shape[2] in (3, 4)
            and np.array_equal(data[:,:,0], data[:,:,1]) and np.array_equal(data[:,:,0], data[:,:,2])):
        return data[:,:,0]
    raise ValueError(f"Ambiguous stencil channels: {data.shape}")


def static_quality(ground, prefix, heads, *, zero_wind=True):
    """Count unblended class samples on the six range faces, not duplicated RGB views."""
    evidence = (ground / (prefix + "_static.csv")).read_text(encoding="utf-8-sig")
    fields = evidence.strip().split(",")
    frames, sweeps, vehicles, peds, views = map(int, fields[:5])
    if views != 18 or frames < views or sweeps < views:
        raise ValueError("Static scene did not run across all headings")
    if len(fields) != (8 if zero_wind else 5):
        raise ValueError("Wind evidence does not match the static capture settings")
    wind = dict(target_mps=None)
    if zero_wind:
        checks = int(fields[5])
        before, after = map(float, fields[6:])
        # One readback at each view boundary and every tick inside a view.
        if (not 3 * views <= checks <= frames + 2 * views
                or not math.isfinite(before) or before < 0 or not 0 <= after <= .001):
            raise ValueError("Invalid zero-wind readback")
        wind = dict(target_mps=0, checks=checks, max_before_mps=before, max_after_mps=after)
    counts = np.zeros(256, dtype=np.int64)
    channels = {}
    for head in heads[:6]:
        data = cv2.imread(str(ground / (prefix + head + "_stencil.png")), cv2.IMREAD_UNCHANGED)
        samples = stencil_channel(data)
        channels[head] = 1 if data.ndim == 2 else data.shape[2]
        projection = load(ground / (prefix + head + "_projection.json"))
        if "clear_stencil" in projection and np.any(samples != projection["clear_stencil"]):
            raise ValueError(f"Invalid stencil for a cleared face at {prefix}{head}")
        counts += np.bincount(samples.ravel(), minlength=256)
    if np.count_nonzero(counts) < 2:
        raise ValueError("Degenerate stencil readback")
    actors = int(counts[1] + counts[2])
    return dict(frames=frames, sweeps=sweeps, vehicle_hides=vehicles, ped_hides=peds, wind=wind,
                views=views, samples=int(counts.sum()), actor_pixels=actors, channels=channels,
                flagged_pixels=int(counts[np.isin(np.arange(256) & 15, (1, 2))].sum()),
                histogram={str(k): int(counts[k]) for k in np.flatnonzero(counts)})


def clear_prefix(ground, prefix):
    for file in ground.glob(prefix + "_*"):
        if file.is_file():
            file.unlink()


def publish(session, output, pair, prefix, heads):
    import tomllib
    from export_metric_depth import metric_image, write_metric_image
    from panorama_cache import stitch
    from tests.verify_live_pilot import camera
    ground = session / "ground-view-pano"
    rows = {Path(r["file"]).name: r for r in read_rows(session / "metadata.csv")
            if Path(r["file"]).name.startswith(prefix + "_")}
    if set(rows) != {prefix + h for h in heads}:
        raise ValueError("Incomplete perspective metadata for " + prefix)
    expected = {"RAIN": {"RAIN", "RAINING"}, "FOGGY": {"FOGGY"}, "OVERCAST": {"OVERCAST"},
                "EXTRASUNNY": {"EXTRASUNNY"}}[pair["weather"]]
    for r in rows.values():
        if r["weather"].upper() not in expected or r["time"] != pair["clock"] + ":00":
            raise ValueError(f"{prefix}: requested {pair['clock']} {pair['weather']}, observed {r['time']} {r['weather']}")
    cams = [load(ground / (prefix + h + "_camera.json")) for h in heads]
    poses = np.stack([camera(ground / (prefix + h + "_camera.json"), 1024) for h in heads])
    centers = poses[:, :3, 3]
    np.testing.assert_allclose(centers, np.broadcast_to(centers[0], centers.shape), atol=.02, rtol=0)
    offset_m = float(np.linalg.norm(centers[0] - pair["baseline_center"]))
    if offset_m > POSE_TOLERANCE_M:
        raise ValueError(f"{prefix}: camera is {offset_m:.3f} m from archived center")
    config = tomllib.loads((session / "config.local.toml").read_text())
    quality = None
    if pair.get("static_scene"):
        quality = static_quality(ground, prefix, heads, zero_wind=config["Generation"].get("ZeroWind", True))
    if quality and quality["flagged_pixels"] and pair.get("attempt", 1) == 1:
        save(session / (prefix + "-retry.json"), dict(pair=pair, qc=quality, time=time.time()))
        clear_prefix(ground, prefix)
        print(f"Retry {pair['station']} {pair['condition']}, {quality['flagged_pixels']} suspect samples", flush=True)
        return False
    stitch_meta = load(ground / (prefix + "_rgb-stitch.json"))
    jxl = config["Panorama"].get("AtlasFormat") == "jxl"
    if quality and not jxl:
        raise ValueError("The static pilot requires JPEG XL")
    if jxl and stitch_meta.get("encoding") != atlas_media.RGB_ENCODING:
        raise ValueError("The stitch worker did not produce the requested JPEG XL encoding")
    rgb_name, range_name = atlas_media.JXL if jxl else atlas_media.LEGACY
    source = ground / (prefix + "_rgb" + Path(rgb_name).suffix)
    if digest(source) != stitch_meta["panorama_sha256"] or stitch_meta["version"] != "atlas-rgb-radial-border-v2":
        raise ValueError("Unexpected panorama stitch or checksum")
    rgb = atlas_media.read_rgb(source)
    if rgb.shape != (2048, 4096, 3) or rgb.std() <= 1:
        raise ValueError("Invalid stitched RGB")
    metrics = stitch([metric_image(ground, prefix + h, radial=True) for h in heads[:6]])
    if metrics.shape != (2048, 4096) or metrics.dtype != np.float32 or not np.isfinite(metrics).all() or metrics.min() < 0 or metrics.max() <= 0:
        raise ValueError("Invalid ground range in metres")
    dest = output / pair["station"] / pair["condition"]
    dest.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        stage = Path(temp) / "pair"
        stage.mkdir()
        shutil.copyfile(source, stage / rgb_name)
        if jxl:
            try:
                metrics = atlas_media.write_range(stage / range_name, metrics)
                encoding = dict(atlas_media.RANGE_ENCODING, shape=list(metrics.shape), effort=atlas_media.EFFORT)
            except atlas_media.UnrepresentableRange:
                if quality:
                    raise
                range_name = atlas_media.LEGACY[1]
                encoding = dict(codec="float32-exr", reason="outside mm24 range")
        if range_name == atlas_media.LEGACY[1]:
            write_metric_image(stage / range_name, metrics)
            np.testing.assert_array_equal(cv2.imread(str(stage / range_name), cv2.IMREAD_UNCHANGED), metrics)
        hashes = {p.name: digest(p) for p in stage.iterdir()}
        if hashes[rgb_name] != stitch_meta["panorama_sha256"]:
            raise OSError("Published RGB differs from stitched RGB")
        record = dict(station_id=pair["station_id"], condition=pair["condition"], session=session.name,
                      prefix=prefix, requested_clock=pair["clock"], requested_weather=pair["weather"],
                      archived_center_offset_m=offset_m, ground_center=centers[0].tolist(),
                      rgb_stitch=stitch_meta, sha256=hashes, range_positive=int(np.count_nonzero(metrics)),
                      range_max_m=float(metrics.max()), pose_review=False, completed=time.time(),
                      views=[dict(heading=h, observed=rows[prefix+h], camera=c) for h,c in zip(heads,cams)],
                      depth_projections=[load(ground / (prefix+h+"_projection.json")) for h in heads[:6]])
        if jxl:
            record["range_encoding"] = encoding
        if quality:
            record["wind"] = quality.pop("wind")
            record.update(static_scene=quality, attempt=pair["attempt"],
                          needs_review=bool(quality["flagged_pixels"]))
        atlas_media.media_names(record)
        save(stage / "capture.json", record)
        previous = dest.with_suffix(".previous")
        if dest.exists():
            old = load(dest / "capture.json")
            if (old["station_id"] != pair["station_id"] or old["condition"] != pair["condition"]
                    or old["archived_center_offset_m"] <= POSE_TOLERANCE_M):
                raise ValueError(f"Unexpected existing pair in {dest}")
            dest.rename(previous)
        stage.rename(dest)
        if previous.exists():
            for name in (*atlas_media.media_names(load(previous / "capture.json")), "capture.json"):
                (previous / name).unlink(missing_ok=True)
            previous.rmdir()
    # The game has drained its requests and checkpointed this exact prefix.
    clear_prefix(ground, prefix)
    print(f"Verified {pair['station']} {pair['condition']}, baseline pose delta {offset_m:.3f} m", flush=True)
    return True


def monitor(session, output, runtime, worker, on_verified=None, check_progress=None):
    import tomllib
    sys.path.insert(0, str(runtime))
    heads = tomllib.loads((session / "config.local.toml").read_text())["Panorama"]["PanoramaHeadings"]
    pairs = load(session / "pairs.json")
    completed = set()
    accepted = 0
    last = time.monotonic()
    while len(completed) != len(pairs):
        if check_progress:
            check_progress(session)
        if worker.poll() is not None:
            raise RuntimeError(f"Recorder exited with {worker.returncode}. See {session}/logs/launcher.log")
        try:
            targets = read_rows(session / "render_targets.csv")
        except PermissionError:
            targets = []
        for i, row in enumerate(targets):
            if i in completed or (row.get("rendered") or "").lower() != "true":
                continue
            published = publish(session, output, pairs[i], f"urban_{i:07}", heads)
            completed.add(i)
            accepted += int(published)
            if published and on_verified:
                on_verified(pairs[i])
            last = time.monotonic()
        if (session / ".battery-pause").exists():
            last = time.monotonic()
        if time.monotonic() - last > (510 if not completed else 150):
            raise RuntimeError("No new capture checkpoint in " + str(session))
        time.sleep(.4)
    save(session / "verified.json", dict(count=accepted, attempts=len(completed), time=time.time()))
