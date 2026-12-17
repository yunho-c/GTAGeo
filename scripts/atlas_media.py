"""Media codecs and inventory checks for ground atlas capture directories."""
import json
import os
from pathlib import Path
import shutil
import subprocess

os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")
import cv2
import numpy as np


RGB_DISTANCE = 0.5
EFFORT = 7
RGB_ENCODING = dict(codec="jxl", distance=RGB_DISTANCE, effort=EFFORT)
RANGE_ENCODING = dict(codec="jxl-mm24-v1", units="mm", invalid=0, geometry="radial",
                      planes=["low16", "high8"], layout="vertical", quantization="nearest",
                      modular_lossless=True)
LEGACY = ("panorama.jpg", "range_m.exr")
JXL = ("panorama.jxl", "range_m.jxl")
FALLBACK = (JXL[0], LEGACY[1])


def tool(name):
    override = os.environ.get("GTAGEO_JXL_BIN")
    local = os.environ.get("LOCALAPPDATA")
    if override:
        binary = shutil.which(str(Path(override).resolve() / name))
    else:
        binary = (local and shutil.which(str(Path(local) / "GTAGeo/libjxl/0.13.0/bin" / name)))
        binary = binary or shutil.which(name)
    if not binary:
        raise FileNotFoundError(f"Install libjxl tools or set GTAGEO_JXL_BIN to the directory containing {name}")
    return binary


def _run(name, data, *options):
    result = subprocess.run([tool(name), "-", "-", "--num_threads=4", *options],
                            input=data, capture_output=True, timeout=90,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode or not result.stdout:
        raise OSError(f"{name} failed: {result.stderr.decode(errors='replace')[-800:]}")
    return result.stdout


def _encode(pixels, extension, *options):
    ok, pnm = cv2.imencode(extension, pixels)
    if not ok:
        raise OSError("Cannot encode intermediate " + extension)
    return _run("cjxl", pnm.tobytes(), "-e", str(EFFORT), *options)


def _decode(data, fmt):
    pnm = _run("djxl", data, "--output_format=" + fmt)
    image = cv2.imdecode(np.frombuffer(pnm, np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None:
        raise ValueError("Invalid decoded JPEG XL pixels")
    return image


def encode_rgb(bgr, *, distance=RGB_DISTANCE):
    """Accept the native OpenCV order of the calibrated stitch."""
    if bgr.dtype != np.uint8 or bgr.ndim != 3 or bgr.shape[2] != 3:
        raise ValueError("Expected 8-bit BGR panorama")
    return _encode(bgr, ".ppm", "-d", str(distance))


def read_rgb(path, *, reversible_jpeg=False):
    if reversible_jpeg:
        jpeg = _run("djxl", path.read_bytes(), "--output_format=jpg")
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    elif path.suffix == ".jxl":
        image = _decode(path.read_bytes(), "ppm")
    else:
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None or image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError(f"Invalid RGB in {path}")
    return image


class UnrepresentableRange(ValueError):
    """A valid float range would overflow mm24 or be confused with an invalid pixel."""


def pack_range(meters):
    if (meters.ndim != 2 or meters.dtype != np.float32 or not meters.size
            or not np.isfinite(meters).all() or meters.min() < 0):
        raise ValueError("Expected finite nonnegative float32 meters")
    rounded = np.rint(meters.astype(np.float64) * 1000)
    if rounded.max() >= 2**24 or not np.array_equal(rounded == 0, meters == 0):
        raise UnrepresentableRange("Cannot represent range in 24-bit millimeters")
    mm = rounded.astype(np.uint32)
    return np.vstack(((mm & 65535).astype(np.uint16), (mm >> 16).astype(np.uint16)))


def unpack_range_mm(planes):
    """Recover the exact integer samples before conversion to floating-point meters."""
    if (planes.dtype != np.uint16 or planes.ndim != 2 or not planes.size or planes.shape[0] % 2):
        raise ValueError("Expected two stacked uint16 range planes")
    low, high = np.vsplit(planes, 2)
    if high.max() > 255:
        raise ValueError("Invalid upper byte of mm24 range")
    return low.astype(np.int32) | (high.astype(np.int32) << 16)


def unpack_range(planes):
    return unpack_range_mm(planes).astype(np.float32) / np.float32(1000)


def write_range(path, meters):
    """Write in a private staging folder and verify the actual bytes before publication."""
    planes = pack_range(meters)
    path.write_bytes(_encode(planes, ".pgm", "-m", "1", "-d", "0"))
    decoded = _decode(path.read_bytes(), "pgm")
    if decoded.dtype != np.uint16 or not np.array_equal(planes, decoded):
        raise ValueError("Lossless JPEG XL changed the packed millimeters")
    restored = unpack_range(decoded)
    if not np.array_equal(restored == 0, meters == 0):
        raise ValueError("Range validity mask changed")
    return restored


def media_names(record):
    """Only known, matching filename and encoding combinations may enter the archive."""
    names = set(record["sha256"])
    if (names == set(LEGACY) and "range_encoding" not in record
            and "encoding" not in record.get("rgb_stitch", {})):
        return LEGACY
    if names == set(JXL) or names == set(FALLBACK):
        rgb = record["rgb_stitch"]
        if (rgb.get("encoding", {}).get("codec") != "jxl"
                or rgb["panorama_sha256"] != record["sha256"][JXL[0]]):
            raise ValueError("Missing or inconsistent RGB encoding")
        info = record.get("range_encoding", {})
        expected = dict(RANGE_ENCODING, shape=[2048, 4096])
        if names == set(JXL) and all(info.get(k) == v for k, v in expected.items()):
            return JXL
        if names == set(FALLBACK) and info.get("codec") == "float32-exr":
            return FALLBACK
    raise ValueError("Unknown or incomplete atlas media pair")


def _read_exr(path):
    try:
        depth = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    except cv2.error:
        depth = None
    if depth is not None:
        return depth
    # Some Windows OpenCV wheels ship without an EXR codec.
    try:
        import OpenEXR
    except ImportError as exc:
        raise ValueError(f"Cannot decode {path}. Install OpenEXR for the Y-channel reader.") from exc
    with OpenEXR.File(str(path)) as image:
        return image.channels()["Y"].pixels


def read_range_mm(directory, record=None):
    """Read native mm24 JPEG XL into signed integers for exact range differences."""
    directory = Path(directory)
    if record is None:
        record = json.loads((directory / "capture.json").read_text(encoding="utf-8-sig"))
    if media_names(record) != JXL:
        raise ValueError(f"Expected native mm24 range in {directory}")
    mm = unpack_range_mm(_decode((directory / JXL[1]).read_bytes(), "pgm"))
    if mm.shape != (2048,4096) or np.count_nonzero(mm) != record["range_positive"]:
        raise ValueError(f"Invalid dimensions or validity count in {directory}")
    return mm


def read_range(directory, record=None):
    """Decode radial metres independently of the RGB image."""
    directory = Path(directory)
    if record is None:
        record = json.loads((directory / "capture.json").read_text(encoding="utf-8-sig"))
    _, depth_name = media_names(record)
    path = directory / depth_name
    depth = unpack_range(_decode(path.read_bytes(), "pgm")) if path.suffix == ".jxl" else _read_exr(path)
    if (depth is None or depth.shape != (2048, 4096)
            or depth.dtype != np.float32 or not np.isfinite(depth).all() or depth.min() < 0
            or np.count_nonzero(depth) != record["range_positive"]):
        raise ValueError(f"Invalid media dimensions, range or validity count in {directory}")
    return depth


def read_pair(directory, record=None):
    """Return a BGR uint8 panorama and its radial range in float32 meters."""
    directory = Path(directory)
    if record is None:
        record = json.loads((directory / "capture.json").read_text(encoding="utf-8-sig"))
    rgb_name, _ = media_names(record)
    encoding = record.get("rgb_stitch", {}).get("encoding", {})
    bgr = read_rgb(directory / rgb_name, reversible_jpeg=encoding.get("reversible_jpeg", False))
    if bgr.shape != (2048, 4096, 3):
        raise ValueError(f"Invalid panorama dimensions in {directory}")
    return bgr, read_range(directory, record)


def read_pair_with_geometry(directory, reference):
    """Join the original BGR and range with the corresponding static_geometry.View."""
    directory = Path(directory)
    record = json.loads((directory / "capture.json").read_text(encoding="utf-8-sig"))
    view = reference.for_capture(record)
    bgr, depth = read_pair(directory, record)
    return bgr, depth, view
