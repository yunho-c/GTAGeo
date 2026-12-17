"""Cached RGB projection for the 1024-square, 90-degree GTA-SfM atlas cameras."""
from contextlib import ExitStack
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import cv2
import numpy as np


VERSION = "atlas-rgb-radial-border-v2"
SIDE = 1024
HEADINGS = "N S E W U D NE NW SE SW UN US UE UW DN DS DE DW".split()
K1, K2 = 0.01034, 0.00214


def camera_rotations(cameras):
    center = (SIDE - 1) / 2
    intrinsic = [[SIDE / 2, 0, center], [0, SIDE / 2, center], [0, 0, 1]]
    if len(cameras) != len(HEADINGS):
        raise ValueError("Expected 18 atlas RGB camera records")
    rotations = []
    for camera in cameras:
        if camera["resolution"] != [SIDE, SIDE] or not np.allclose(camera["K"], intrinsic):
            raise ValueError("RGB camera does not match the calibrated atlas intrinsics")
        pose = np.asarray(camera["camera_to_world"], dtype=np.float32)
        if pose.shape != (4, 4) or not np.isfinite(pose[:3, :3]).all():
            raise ValueError("Invalid atlas RGB camera rotation")
        rotations.append(pose[:3, :3])
    return np.stack(rotations)


def _build(directory, rotations):
    height, width = 2 * SIDE, 4 * SIDE
    center = (SIDE - 1) / 2
    longitude = np.linspace(-np.pi, np.pi, width, dtype=np.float32)
    latitude = np.linspace(np.pi / 2, -np.pi / 2, height, dtype=np.float32)
    east, north = np.sin(longitude), np.cos(longitude)
    normalizer = np.zeros((height, width), np.float32)
    tiles = []
    offset = 0
    with ExitStack() as stack:
        streams = [stack.enter_context((directory / name).open("wb"))
                   for name in ("x.f32", "y.f32", "weight.f32")]
        for top in range(0, height, 64):
            rows = slice(top, top + 64)
            pitch = latitude[rows, None]
            rays = np.stack(np.broadcast_arrays(np.cos(pitch) * east, np.cos(pitch) * north,
                                                np.sin(pitch)), axis=-1)
            for face, rotation in enumerate(rotations):
                x, y, z = (rays @ rotation).transpose(2, 0, 1)
                visible = (z > np.abs(x)) & (z > np.abs(y))
                if not visible.any():
                    continue
                x = np.divide(x, z, out=np.zeros_like(x), where=visible)
                y = np.divide(y, z, out=np.zeros_like(y), where=visible)
                radius_sq = x * x + y * y
                scale = (SIDE / 2) * (1 + radius_sq * (K1 + K2 * radius_sq))
                dx, dy = x * scale, y * scale
                weight = np.maximum(center - np.maximum(np.abs(dx), np.abs(dy)), 0) * visible
                normalizer[rows] += weight
                # Cache occupied longitude intervals, including separate intervals at the wrap.
                columns = (weight > 0).any(axis=0)
                edges = np.flatnonzero(np.diff(columns, prepend=False, append=False))
                for left, right in edges.reshape(-1, 2).tolist():
                    span = slice(left, right)
                    feather = np.ascontiguousarray(weight[:, span])
                    for array, stream in zip((center + dx[:, span], center + dy[:, span], feather), streams):
                        array.tofile(stream)
                    tiles.append((face, top, top + feather.shape[0], left, right, offset))
                    offset += feather.size
    if np.any(normalizer <= 0) or not np.isfinite(normalizer).all():
        raise ValueError("Recorded atlas RGB cameras leave uncovered pixels")
    np.save(directory / "normalizer.npy", normalizer)
    (directory / "tiles.json").write_text(json.dumps(tiles), encoding="utf-8")


@lru_cache(maxsize=2)
def _maps(base, rotation_bytes):
    key = hashlib.sha256(rotation_bytes).hexdigest()
    directory = base / f"{VERSION}-{SIDE}-f32-{key}"
    if not directory.is_dir():
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temp:
            stage = Path(temp) / "map"
            stage.mkdir()
            _build(stage, np.frombuffer(rotation_bytes, dtype="<f4").reshape(18, 3, 3))
            try:
                stage.rename(directory)
            except OSError:
                if not directory.is_dir():
                    raise
    return (json.loads((directory / "tiles.json").read_text()),
            np.memmap(directory / "x.f32", dtype=np.float32, mode="r"),
            np.memmap(directory / "y.f32", dtype=np.float32, mode="r"),
            np.memmap(directory / "weight.f32", dtype=np.float32, mode="r"),
            np.load(directory / "normalizer.npy", mmap_mode="r"))


def stitch(faces, cameras):
    if int(cv2.__version__.split(".")[0]) < 5:
        raise RuntimeError("The calibrated RGB stitch requires OpenCV 5 floating-point remap")
    if len(faces) != 18 or any(f.shape != (SIDE, SIDE, 3) or f.dtype != np.uint8 for f in faces):
        raise ValueError("Expected 18 calibrated 1024-square RGB faces")
    rotations = camera_rotations(cameras).astype("<f4", copy=False)
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "GTAGeo/panorama-cache"
    tiles, x, y, weights, normalizer = _maps(base, rotations.tobytes())
    out = np.zeros((*normalizer.shape, 3), dtype=np.float32)
    for face, top, bottom, left, right, start in tiles:
        shape = (bottom - top, right - left)
        end = start + shape[0] * shape[1]
        weight = weights[start:end].reshape(shape)
        pixels = cv2.remap(faces[face], x[start:end].reshape(shape), y[start:end].reshape(shape),
                           cv2.INTER_LINEAR)
        out[top:bottom, left:right] += pixels * weight[..., None]
    out /= normalizer[..., None]
    np.rint(out, out=out)
    return np.clip(out, 0, 255, out=out).astype(np.uint8)


def enabled(config, paths):
    if len(paths) != 18 or not paths[0].name.endswith("_rgb.jpg") or config["Generation"]["Resolution"] != SIDE:
        return False
    panorama = config["Panorama"]
    requested = panorama.get("RGBStitchVersion")
    if requested is not None:
        if requested != VERSION:
            raise ValueError(f"Unrecognized atlas RGB stitch version {requested!r}")
        return True
    if not config["Generation"].get("ExportOpenCVCameras", False):
        return False
    plan = Path(config["Paths"]["Data"]) / "plan.json"
    return plan.is_file() and json.loads(plan.read_text(encoding="utf-8-sig")).get("spacing_m") == 20


def _replace(path, data):
    f = tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".partial", delete=False)
    temporary = Path(f.name)
    try:
        with f:
            f.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _publish(paths, output):
    prefix = output.name.removesuffix("_rgb" + output.suffix)
    if output.name == prefix or [p.name for p in paths] != [f"{prefix}_{h}_rgb.jpg" for h in HEADINGS]:
        raise ValueError("Atlas RGB faces must belong to this station in the calibrated heading order")
    cameras = [json.loads(p.with_name(p.name.removesuffix("_rgb.jpg") + "_camera.json")
                          .read_text(encoding="utf-8-sig")) for p in paths]
    faces = [cv2.imread(str(path), cv2.IMREAD_COLOR) for path in paths]
    if any(f is None for f in faces):
        raise ValueError("Missing or undecodable RGB face")
    pano = stitch(faces, cameras)
    meta = dict(version=VERSION, opencv=cv2.__version__)
    if output.suffix == ".jxl":
        from scripts.atlas_media import RGB_ENCODING, encode_rgb
        encoded = encode_rgb(pano)
        meta["encoding"] = RGB_ENCODING
    elif output.suffix == ".jpg":
        ok, encoded = cv2.imencode(".jpg", pano, [cv2.IMWRITE_JPEG_QUALITY, 100])
        if not ok:
            raise OSError("Could not encode atlas RGB panorama")
    else:
        raise ValueError(f"Unsupported atlas RGB format {output.suffix}")
    _replace(output, encoded)
    marker = output.with_name(prefix + "_rgb-stitch.json")
    meta["panorama_sha256"] = hashlib.sha256(encoded).hexdigest()
    _replace(marker, json.dumps(meta).encode("utf-8"))


def write_if_enabled(config, paths, output):
    if not enabled(config, paths):
        return None
    if config["Panorama"].get("AtlasFormat") == "jxl":
        output = output.with_suffix(".jxl")
    if int(cv2.__version__.split(".")[0]) >= 5:
        _publish(paths, output)
    else:
        python = config["Panorama"].get("RGBStitchPython") or os.environ.get("GTAGEO_ATLAS_RGB_PYTHON")
        local = Path(__file__).with_name("atlas-rgb-python.txt")
        if not python and local.is_file():
            python = local.read_text(encoding="utf-8").strip()
        if not python:
            raise RuntimeError("Set Panorama.RGBStitchPython to the OpenCV 5 interpreter for atlas RGB")
        subprocess.run([python, str(Path(__file__).resolve()), str(output), *map(str, paths)], check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return output


if __name__ == "__main__":
    _publish([Path(p) for p in sys.argv[2:]], Path(sys.argv[1]))
