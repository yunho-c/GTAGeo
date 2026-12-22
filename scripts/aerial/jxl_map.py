"""Publish a single georeferenced index for production color and both height scales."""

import argparse
import csv
from pathlib import Path

import numpy as np

from .. import atlas_media as media
from . import jxl_height, run
from .production import SIZE, STEP, frame_name
from .views import RGB_QUALITY

RGB = f"q{RGB_QUALITY}"
LAYERS = {"rgb": RGB, "height": "height/12.5cm", "height_1m": "height/1m"}
POSITION = ("seq", "grid_x", "grid_y", "west_m", "south_m", "east_m", "north_m")


def pam_header(width, height):
    # P7 is interleaved RGBA, without OpenCV's BGR channel convention.
    return (
        f"P7\nWIDTH {width}\nHEIGHT {height}\nDEPTH 4\nMAXVAL 255\n"
        "TUPLTYPE RGB_ALPHA\nENDHDR\n"
    ).encode("ascii")


def decode_rgba(data, side=SIZE // 2):
    """Decode a square tile as uint8 RGBA. Alpha is the authoritative validity mask."""
    raw = media._run("djxl", data, "--output_format=pam")
    header = pam_header(side, side)
    if not raw.startswith(header) or len(raw) != len(header) + side * side * 4:
        raise ValueError("Expected a full RGBA8 cell")
    return np.frombuffer(raw, np.uint8, offset=len(header)).reshape(side, side, 4)


def read_pair(folder, seq, *, coarse=False):
    """Return aligned RGBA8 and absolute height in metres, at 12.5 cm or 1 m for Z."""
    name = frame_name(seq) + ".jxl"
    rgba = decode_rgba((folder / RGB / name).read_bytes())
    layer = "height_1m" if coarse else "height"
    z = jxl_height.decode((folder / LAYERS[layer] / name).read_bytes())
    step = 8 if coarse else 1
    if z.shape != rgba[::step, ::step, 3].shape:
        raise ValueError("Inconsistent height tile dimensions")
    if not coarse and np.any((rgba[:, :, 3] != 0) & ~np.isfinite(z)):
        raise ValueError("Missing height at a valid color pixel")
    return rgba, z


def table(path):
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    by_id = {int(row["seq"]): row for row in rows}
    if not rows or len(by_id) != len(rows) or min(by_id) < 1:
        raise ValueError(f"Invalid station IDs in {path}")
    return by_id


def assemble(root, out):
    """Check all three completed exports against the source grid before pairing cells."""
    from . import rasters as r
    from .mosaic import PITCH, SIDE

    source = run.read(root / "verified.json")
    cells = root / "cells.csv"
    digest = run.digest(cells)
    records = table(cells)
    if (
        digest != run.read(root / "written.json")["cells_sha256"]
        or len(records) != source["cells"]
    ):
        raise ValueError("Source grid changed")
    source_names = {"rgb": r.FULL, "height": r.DSM, "height_1m": r.SMALL_Z}
    paired = {}
    manifests = {}
    crs = None
    for key, relative in LAYERS.items():
        folder = out / relative
        info = run.read(folder / "manifest.json")
        if crs is None:
            crs = info["crs_wkt"]
        index = folder / "tiles.csv"
        rows = table(index)
        factor = 8 if key == "height_1m" else 1
        if (
            info["index_sha256"] != run.digest(index)
            or info["frames_sha256"] != source["frames_sha256"]
            or info["cells_sha256"] != digest
            or info["bounds_m"] != source["bounds_m"]
            or info["crs_wkt"] != crs
            or info["tile_m"] != STEP
            or info["tile_pixels"] != SIDE // factor
            or info["pixel_m"] != PITCH * factor
            or info["cells"] != len(rows)
            or rows.keys() != records.keys()
            or (
                key == "rgb"
                and (info["quality"] != RGB_QUALITY or info["alpha_distance"] != 0)
            )
            or (
                key != "rgb"
                and (
                    info["encoding"] != jxl_height.ENCODING
                    or info["source"] != source_names[key]
                )
            )
        ):
            raise ValueError(f"Invalid {key} catalog")
        manifests[key] = {
            "path": relative,
            "bytes": info["bytes"],
            "manifest_sha256": run.digest(folder / "manifest.json"),
        }
        for seq, row in rows.items():
            original = records[seq]
            x, y = int(original["grid_x"]), int(original["grid_y"])
            pos = (
                seq,
                x,
                y,
                x * STEP,
                y * STEP,
                (x + 1) * STEP,
                (y + 1) * STEP,
            )
            if (
                tuple(int(row[k]) for k in POSITION) != pos
                or row["source_sha256"] != original[source_names[key] + "_sha256"]
                or float(row["pixel_m"]) != info["pixel_m"]
                or row["file"] != frame_name(seq) + ".jxl"
                or run.digest(folder / row["file"]) != row["sha256"]
            ):
                raise ValueError(f"Unmatched or damaged {key} tile {seq}")
            item = paired.setdefault(seq, dict(zip(POSITION, pos, strict=True)))
            item[key] = relative + "/" + row["file"]
            item[key + "_valid"] = int(row["valid_pixels"])
    index = out / "tiles.csv"
    tmp = index.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(next(iter(paired.values()))))
        writer.writeheader()
        writer.writerows(paired[k] for k in sorted(paired))
    tmp.replace(index)
    result = {
        "frames_sha256": source["frames_sha256"],
        "cells_sha256": digest,
        "cells": len(records),
        "bounds_m": source["bounds_m"],
        "crs_wkt": crs,
        "tile_m": STEP,
        "pixel_m": PITCH,
        "coarse_pixel_m": PITCH * 8,
        "rgb_quality": RGB_QUALITY,
        "height_encoding": jxl_height.ENCODING,
        "layers": manifests,
        "index": index.name,
        "index_sha256": run.digest(index),
    }
    run.save(out / "manifest.json", result)
    return result


def export(root, workers=3):
    """Generate missing layers. Completed trials of other RGB qualities stay separate."""
    from . import jxl_tiles

    out = root / "jxl"
    if not (out / RGB / "manifest.json").is_file():
        jxl_tiles.export(root, out, [RGB_QUALITY], workers)
    if any(
        not (out / LAYERS[key] / "manifest.json").is_file()
        for key in ("height", "height_1m")
    ):
        jxl_height.export(root, out / "height", workers)
    return assemble(root, out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("orthomap", type=Path)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    result = export(args.orthomap, args.workers)
    print("Verified", result["cells"], "paired stations", args.orthomap / "jxl")
