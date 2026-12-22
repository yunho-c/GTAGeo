"""Calibrated 2048 px RGB, camera-axis depth and stencil for a five-view survey."""

import csv
import shutil
import tempfile
from pathlib import Path

from .. import atlas_media as media
from . import archive, production, run
from .archive import cv2, np
from .production import FOV, SIZE, frame_name

FACES = "".join(archive.BEARINGS)
FILES = ("rgb.jxl", "z_m.jxl", "stencil.png")
Z_ENCODING = dict(media.RANGE_ENCODING, geometry="axial", effort=media.EFFORT)
# The map and individual production views share a color policy. Street View
# keeps its own settings, as do aerial catalogs created before this field.
RGB_QUALITY = 90
RGB_ENCODING = {"codec": "jxl", "quality": RGB_QUALITY, "effort": media.EFFORT}
LEGACY_RGB = {"codec": "jxl", "distance": 0.5, "effort": 7}


def survey_encoding(plan):
    encoding = plan.get("rgb_encoding", LEGACY_RGB)
    if encoding not in (RGB_ENCODING, LEGACY_RGB):
        raise ValueError("Unsupported aerial RGB encoding")
    return encoding


def encode_rgb(bgr, encoding):
    if encoding == LEGACY_RGB:
        return media.encode_rgb(bgr, distance=encoding["distance"])
    if encoding != RGB_ENCODING:
        raise ValueError("Unsupported aerial RGB encoding")
    return media._encode(bgr, ".ppm", "-q", str(RGB_QUALITY))


def planned(row, face):
    return dict(
        row,
        pitch_deg="-90" if face == "D" else "-55",
        yaw_deg=str(archive.BEARINGS[face]),
    )


def check(rec, row, face, sha, settle, *, condition=None, rgb_encoding=None):
    observed = rec["observed"]
    expected = (
        condition
        if condition is not None
        else {"time": "11:00:00", "weather": "EXTRASUNNY"}
    )
    static = rec["static"]
    pct = expected.get("fog_suppression_pct", 0)
    modifier = rec.get("fog_modifier")
    if pct:
        if not modifier or modifier["strength_pct"] != pct or modifier["index"] < 0:
            raise ValueError("Missing or mismatched recorded fog modifier")
    elif modifier is not None:
        raise ValueError("Unexpected fog modifier record")
    if (
        rec["seq"] != int(row["seq"])
        or rec["face"] != face
        or rec["planned"] != planned(row, face)
        or rec["plan_sha256"] != sha
        or rec["size"] != SIZE
        or rec["settle_ms"] != settle
        or rec.get("condition") != condition
        or observed["time"] != expected["time"]
        or run.observed_weather(observed["weather"]) != expected["weather"]
        or float(observed["FOV"]) != FOV
        or not 0 < rec["valid_fraction"] <= 1
        or not rec["rgb_std"] > 0
        or not rec["median_depth_m"] > 0
        or len(static) != 8
        or int(static[4]) != len(rec["station_faces"])
        or face not in rec["station_faces"]
        or int(static[5]) < 1
        or not 0 <= float(static[7]) <= 0.01
        or rec["gpu_projection"]["source"] != "rage_matrices.gWorldViewProj"
        or rec["z_encoding"] != Z_ENCODING
        or rec["rgb_encoding"] not in (RGB_ENCODING, LEGACY_RGB)
        or (rgb_encoding is not None and rec["rgb_encoding"] != rgb_encoding)
    ):
        raise ValueError(f"Survey mismatch at {row['seq']}/{face}")
    archive.check_pose(rec["camera"], row, SIZE, face)


def verify(
    folder, row, face, sha, settle, deep=True, *, condition=None, rgb_encoding=None
):
    rec = run.read(folder / "capture.json")
    check(rec, row, face, sha, settle, condition=condition, rgb_encoding=rgb_encoding)
    if set(rec["sha256"]) != set(FILES):
        raise ValueError(f"Incomplete inventory {folder}")
    if deep:
        for file in FILES:
            if run.digest(folder / file) != rec["sha256"][file]:
                raise ValueError(f"Checksum mismatch {folder / file}")
    return rec


def read_view(folder):
    """Return BGR8, float32 axial metres (0 invalid), stencil8, camera. Use integer pixel centres."""
    folder = Path(folder)
    rec = run.read(folder / "capture.json")
    if rec["z_encoding"] != Z_ENCODING:
        raise ValueError("Expected axial millimetres")
    z = media.unpack_range(media._decode((folder / "z_m.jxl").read_bytes(), "pgm"))
    return (
        media.read_rgb(folder / "rgb.jxl"),
        z,
        cv2.imread(str(folder / "stencil.png"), -1),
        rec["camera"],
    )


def publish(
    folder,
    row,
    face,
    sha,
    settle,
    rec,
    bgr,
    z,
    mask,
    *,
    condition=None,
    rgb_encoding=RGB_ENCODING,
):
    if (
        bgr is None
        or bgr.dtype != np.uint8
        or bgr.shape != (SIZE, SIZE, 3)
        or z is None
        or z.shape != (SIZE, SIZE)
        or mask is None
        or mask.dtype != np.uint8
        or mask.shape != (SIZE, SIZE)
    ):
        raise ValueError(f"Plane size mismatch {folder}")
    rec.update(
        face=face,
        planned=planned(row, face),
        rgb_encoding=rgb_encoding,
        z_encoding=Z_ENCODING,
    )
    if condition is not None:
        rec["condition"] = condition
    check(rec, row, face, sha, settle, condition=condition, rgb_encoding=rgb_encoding)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
        stage = Path(temp) / "publish"
        stage.mkdir()
        color = stage / "rgb.jxl"
        color.write_bytes(encode_rgb(bgr, rgb_encoding))
        pixels = media.read_rgb(color)
        if pixels.shape != bgr.shape:
            raise ValueError("JXL changed dimensions")
        rec["rgb_rmse_8bit"] = cv2.norm(bgr, pixels, cv2.NORM_L2) / (bgr.size**0.5)
        if not rec["rgb_rmse_8bit"] < 10:
            raise ValueError("Decoded RGB disagrees with input")
        # write_range compares the decoded planes and the missing-value mask.
        media.write_range(stage / "z_m.jxl", z)
        shutil.copyfile(rec.pop("_mask"), stage / "stencil.png")
        if not np.array_equal(mask, cv2.imread(str(stage / "stencil.png"), -1)):
            raise ValueError("Stencil changed")
        rec["sha256"] = {file: run.digest(stage / file) for file in FILES}
        run.save(stage / "capture.json", rec)
        stage.rename(folder)
    return verify(
        folder, row, face, sha, settle, condition=condition, rgb_encoding=rgb_encoding
    )


def migrate(original, folder, row, sha, settle, *, rgb_encoding=RGB_ENCODING):
    """The original nadir archive remains intact. Only the new archive uses JXL."""
    rec = archive.verify(original)
    production.check_record(rec, row, sha, settle)

    def read(name):
        return cv2.imread(str(original / name), -1)

    rec.update(
        station_faces="D",
        source="nadir-jpeg100",
        _mask=original / "stencil.png",
        original_capture_sha256=run.digest(original / "capture.json"),
    )
    return publish(
        folder,
        row,
        "D",
        sha,
        settle,
        rec,
        read("rgb.jpg"),
        read("z_m.exr"),
        read("stencil.png"),
        rgb_encoding=rgb_encoding,
    )


def station(flight, row, faces):
    name = frame_name(int(row["seq"]))
    data = flight / "aerial-view"
    marker = data / (name + ".ready")
    times = archive.timing_ms(marker)
    fog = data / (name + ".fog")
    extra = {}
    if fog.is_file():
        strength, index = map(int, fog.read_text(encoding="ascii").split("\t"))
        extra["fog_modifier"] = {"strength_pct": strength, "index": index}
    samples = (data / (name + "_static.csv")).read_text().strip().split(",")
    with (flight / "metadata.csv").open(encoding="utf-8-sig") as stream:
        observed = {
            r["file"].replace("\\", "/").split("/")[-1]: r
            for r in csv.DictReader(stream, delimiter=";")
            if name in r["file"]
        }
    return {
        **extra,
        "session": flight.name,
        "seq": int(row["seq"]),
        "size": SIZE,
        "source": "direct-bgr8",
        "station_faces": faces,
        "static": samples,
        "checkpoint": marker.stat().st_mtime,
        "move_ms": times[0],
        "settled_ms": times[1],
        "readback_ms": times[2],
        "total_ms": times[3],
    }, observed


def from_checkpoint(
    flight,
    folder,
    row,
    face,
    sha,
    settle,
    info,
    observed,
    *,
    condition=None,
    rgb_encoding=RGB_ENCODING,
):
    name = frame_name(int(row["seq"])) + ("" if face == "D" else "_" + face)
    data = flight / "aerial-view"

    def path(suffix):
        return data / (name + "_" + suffix)

    camera = run.read(path("camera.json"))
    archive.check_pose(camera, row, SIZE, face)
    proj = run.read(path("projection.json"))
    rgb, raw, stencil = (
        cv2.imread(str(path(file)), -1)
        for file in ("rgb.bmp", "depth.exr", "stencil.png")
    )
    if rgb is None or raw is None or stencil is None:
        raise ValueError(f"Missing direct buffer {name}")
    z = archive.axial_depth(raw, proj)
    rec = dict(
        info,
        camera=camera,
        gpu_projection=proj,
        observed=observed[name],
        plan_sha256=sha,
        settle_ms=settle,
        _mask=path("stencil.png"),
        valid_fraction=float(np.mean(z > 0)),
        rgb_std=float(cv2.cvtColor(rgb, cv2.COLOR_BGR2GRAY).std()),
        median_depth_m=float(np.median(z[z > 0])),
        stencil_classes=int(np.count_nonzero(np.bincount(stencil.ravel()))),
    )
    result = publish(
        folder,
        row,
        face,
        sha,
        settle,
        rec,
        rgb,
        z,
        stencil,
        condition=condition,
        rgb_encoding=rgb_encoding,
    )
    # Only the ephemeral, newly produced intermediates from this exact view.
    # Retain every marker, camera, projection, static record and flight log.
    for file in ("rgb.bmp", "depth.exr", "stencil.png"):
        path(file).unlink()
    return result
